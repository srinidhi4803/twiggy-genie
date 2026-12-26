"""Collaborative membership and plan authority above the unchanged group planner.

All writes serialize on the room row. For planning/staging, member profiles
are locked in UUID order before invoking the existing organizer/cart service.
Unknown, revoked, stale and replayed tokens never authorize cart changes.
"""

import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth.security import AuthError, token_digest
from backend.cart.service import DIET_STRENGTH, lock_profile
from backend.collaborative_groups.schemas import (
    ChatLobbyState,
    ChatLobbyUpdate,
    ChatRoomCreate,
    InviteGrant,
    MemberPreferences,
    MemberUpdate,
    MemberView,
    RoomCreated,
    RoomSettings,
    RoomSummary,
    RoomView,
)
from backend.group_orders.schemas import GroupApplyResult, GroupOrderRequest, GroupParticipant
from backend.group_orders.service import PLAN_TTL, apply_group_order, plan_group_order
from backend.models import Allergen, GroupRoom, GroupRoomMember, User, UserProfile
from backend.policies.constraints import PolicyViolation

INVITE_TTL = timedelta(hours=24)
MAX_MEMBERS = 20


def account(session: Session, user_id: UUID):
    user = session.get(User, user_id)
    if user is None or not user.is_active or user.is_evaluation or user.email is None:
        raise AuthError("GROUP_ACCOUNT_REQUIRED", "A signed-in customer account is required", 403)
    return user


def _not_found():
    return AuthError("GROUP_NOT_FOUND", "Group not found", 404)


def _invalid_invite():
    return AuthError("INVALID_GROUP_INVITE", "Invitation is invalid, expired or revoked", 404)


def _stale_plan():
    return AuthError(
        "STALE_COLLABORATIVE_PLAN", "Group or member preferences changed; plan again", 409
    )


def _room(session, group_id, user_id, *, owner_only=False, write=False):
    account(session, user_id)
    room = session.scalar(
        select(GroupRoom).where(GroupRoom.id == group_id).with_for_update(read=not write)
    )
    if room is None or session.get(GroupRoomMember, (group_id, user_id)) is None:
        raise _not_found()
    if owner_only and room.owner_id != user_id:
        raise AuthError("GROUP_OWNER_REQUIRED", "Only the group organizer can do this", 403)
    return room


def _ensure_open(room):
    if room.status != "OPEN":
        raise AuthError("GROUP_NOT_OPEN", "This group is no longer open for changes", 409)


def _chat_state(room):
    return ChatLobbyState.model_validate(room.chat_state) if room.chat_state is not None else None


def _require_lobby(room):
    state = _chat_state(room)
    if state is None:
        raise AuthError("GROUP_CHAT_REQUIRED", "This is a manual group room", 409)
    if state.phase != "LOBBY":
        raise AuthError("GROUP_CHAT_STARTED", "The group chat has already started", 409)
    return state


def _ensure_membership_open(room):
    _ensure_open(room)
    if room.chat_state is not None:
        _require_lobby(room)


def _ensure_manual(room):
    if room.chat_state is not None:
        raise AuthError(
            "GROUP_CHAT_WORKFLOW_REQUIRED",
            "Use the group chat workflow instead of the manual group planner",
            409,
        )


def _validate_profile_allergens(session, profiles):
    supported = set(session.scalars(select(Allergen.code)).all())
    if any(
        {entry.allergen_code for entry in profile.allergens} - supported
        for profile in profiles
    ):
        raise PolicyViolation("UNSUPPORTED_ALLERGEN", "Catalogue allergen coverage is insufficient")


def _clear_plan(room):
    room.plan_digest = None
    room.plan_expires_at = None
    room.plan_payload = None


def _changed(room):
    room.version += 1
    _clear_plan(room)


def _members(session, room, *, lock_profiles=False):
    records = list(
        session.execute(
            select(GroupRoomMember, User)
            .join(User, User.id == GroupRoomMember.user_id)
            .where(GroupRoomMember.group_id == room.id)
        ).all()
    )
    if lock_profiles:
        # Acquire exclusive locks in the same order across rooms. The normal
        # commerce layer can then re-enter its own owner's profile lock.
        profiles = {
            user.id: lock_profile(session, user.id)
            for _, user in sorted(records, key=lambda row: row[1].id)
        }
    else:
        profiles = {user.id: session.get(UserProfile, user.id) for _, user in records}
    return [
        (member, user, profiles[user.id])
        for member, user in sorted(
            records,
            key=lambda row: (row[1].id != room.owner_id, row[0].joined_at, row[1].id),
        )
    ]


def _ready(member, user, profile):
    return (
        user.is_active
        and user.email is not None
        and not user.is_evaluation
        and profile is not None
        and member.ready_profile_version == profile.version
    )


def _effective_preferences(preferences, profile, *, chat=False):
    diets = [profile.diet]
    if preferences.diet is not None:
        diets.append(preferences.diet)
    allergens = sorted(
        {entry.allergen_code for entry in profile.allergens} | set(preferences.allergens)
    )
    # Chat rooms have an independently declared personal budget. This is a
    # selection/bill-share constraint, NOT cart or payment authorization.
    budget = preferences.budget if chat else profile.default_budget_paise // 100
    if not chat and preferences.budget is not None:
        budget = min(budget, preferences.budget)
    return max(diets, key=DIET_STRENGTH.__getitem__), allergens, budget


def _summary(room, user_id):
    chat = _chat_state(room)
    return RoomSummary(
        id=room.id,
        title=room.title,
        status=room.status,
        role="owner" if room.owner_id == user_id else "member",
        version=room.version,
        created_at=room.created_at,
        workflow="chat" if chat else "preferences",
        chat_phase=chat.phase if chat else None,
        expected_members=chat.expected_members if chat else None,
    )


def _view(session, room, user_id):
    owner = room.owner_id == user_id
    chat = _chat_state(room)
    rows = _members(session, room)
    owner_profile = next((p for _, u, p in rows if u.id == room.owner_id), None)
    if owner_profile is None:
        raise PolicyViolation("PROFILE_NOT_FOUND", "Organizer profile not found")
    members = []
    for member, user, profile in rows:
        visible = owner or user.id == user_id
        preferences = MemberPreferences.model_validate(member.preferences)
        diet, allergens, budget = (
            _effective_preferences(preferences, profile, chat=chat is not None)
            if visible and profile is not None
            else (None, None, None)
        )
        members.append(
            MemberView(
                user_id=user.id,
                participant_id=user.id.hex,
                email=user.email if visible else None,
                role="owner" if user.id == room.owner_id else "member",
                is_self=user.id == user_id,
                ready=_ready(member, user, profile),
                preferences=preferences if visible else None,
                effective_diet=diet,
                effective_allergens=allergens,
                effective_budget=budget,
            )
        )
    return RoomView(
        **_summary(room, user_id).model_dump(),
        owner_id=room.owner_id,
        settings=RoomSettings.model_validate(room.settings),
        delivery_city=owner_profile.city,
        delivery_address=owner_profile.address_line if owner else None,
        owner_budget=owner_profile.default_budget_paise // 100 if owner else None,
        invite_expires_at=room.invite_expires_at if owner else None,
        members=members,
        chat_started_at=chat.started_at if chat else None,
        staged_result=(
            GroupApplyResult.model_validate(room.staged_result)
            if owner and room.staged_result is not None
            else None
        ),
    )


def _new_invite(room):
    token = secrets.token_urlsafe(32)
    room.invite_digest = token_digest(token)
    room.invite_expires_at = datetime.now(UTC) + INVITE_TTL
    return InviteGrant(group_id=room.id, invite_token=token, expires_at=room.invite_expires_at)


def _new_member(room, user_id):
    return GroupRoomMember(
        group_id=room.id,
        user_id=user_id,
        preferences=MemberPreferences().model_dump(mode="json"),
    )


def create_room(session, user_id, settings):
    account(session, user_id)
    lock_profile(session, user_id)
    room = GroupRoom(
        owner_id=user_id, title=settings.title, settings=settings.model_dump(mode="json")
    )
    session.add(room)
    session.flush()
    session.add(_new_member(room, user_id))
    invite = _new_invite(room)
    session.flush()
    return RoomCreated(group=_view(session, room, user_id), invite=invite)


def _settings_for_chat(request):
    return RoomSettings.model_validate(
        request.model_dump(exclude={"personal_budget", "expected_members"})
    )


def create_chat_room(session, user_id, request: ChatRoomCreate):
    account(session, user_id)
    profile = lock_profile(session, user_id)
    _validate_profile_allergens(session, [profile])
    settings = _settings_for_chat(request)
    chat = ChatLobbyState(expected_members=request.expected_members)
    room = GroupRoom(
        owner_id=user_id, title=settings.title, settings=settings.model_dump(mode="json"),
        chat_state=chat.model_dump(mode="json"),
    )
    session.add(room)
    session.flush()
    member = _new_member(room, user_id)
    member.preferences = MemberPreferences(budget=request.personal_budget).model_dump(mode="json")
    member.ready_profile_version = profile.version
    session.add(member)
    invite = _new_invite(room)
    session.flush()
    return RoomCreated(group=_view(session, room, user_id), invite=invite)


def update_chat_settings(session, user_id, group_id, request: ChatRoomCreate):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_open(room)
    _require_lobby(room)
    rows = _members(session, room, lock_profiles=True)
    _validate_profile_allergens(session, [profile for _, _, profile in rows])
    if len(rows) > request.expected_members:
        raise AuthError("GROUP_SIZE_CONFLICT", "The group already has more participants", 409)
    if any(
        (MemberPreferences.model_validate(member.preferences).budget or 0) > request.budget
        for member, user, _ in rows if user.id != user_id
    ):
        raise AuthError(
            "GROUP_BUDGET_CONFLICT", "A participant's declared budget exceeds the new group budget", 409
        )
    settings = _settings_for_chat(request)
    room.title = settings.title
    room.settings = settings.model_dump(mode="json")
    room.chat_state = ChatLobbyState(expected_members=request.expected_members).model_dump(mode="json")
    for member, user, profile in rows:
        if user.id == user_id:
            member.preferences = MemberPreferences(budget=request.personal_budget).model_dump(mode="json")
            member.ready_profile_version = profile.version
        else:
            # A changed group cap or invitation size requires renewed readiness.
            member.ready_profile_version = None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def update_chat_lobby(session, user_id, group_id, request: ChatLobbyUpdate):
    room = _room(session, group_id, user_id, write=True)
    _ensure_open(room)
    _require_lobby(room)
    settings = RoomSettings.model_validate(room.settings)
    if settings.budget is None or request.budget > settings.budget:
        raise AuthError("GROUP_PERSONAL_BUDGET_EXCEEDED", "Personal budget exceeds group budget", 422)
    profile = lock_profile(session, user_id)
    _validate_profile_allergens(session, [profile])
    member = session.get(GroupRoomMember, (room.id, user_id))
    member.preferences = MemberPreferences(budget=request.budget).model_dump(mode="json")
    member.ready_profile_version = profile.version if request.ready else None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def start_chat(session, user_id, group_id):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_open(room)
    state = _require_lobby(room)
    rows = _members(session, room, lock_profiles=True)
    if len(rows) != state.expected_members:
        raise AuthError("GROUP_MEMBERS_REQUIRED", "Wait until all expected participants join", 409)
    settings = RoomSettings.model_validate(room.settings)
    if not all(
        _ready(member, user, profile)
        and settings.budget is not None
        and (budget := MemberPreferences.model_validate(member.preferences).budget) is not None
        and budget <= settings.budget
        for member, user, profile in rows
    ):
        raise AuthError("GROUP_NOT_READY", "Every participant must confirm their current budget and profile", 409)
    _validate_profile_allergens(session, [profile for _, _, profile in rows])
    room.chat_state = ChatLobbyState(
        phase="CHAT", expected_members=state.expected_members,
        started_at=datetime.now(UTC), profile_versions=_profile_versions(rows),
    ).model_dump(mode="json")
    # Freeze membership and invalidate outstanding invitations in the same transaction.
    room.invite_digest = None
    room.invite_expires_at = None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def reopen_chat_lobby(session, user_id, group_id):
    """Return to setup after a profile change or abandoned chat."""
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_open(room)
    state = _chat_state(room)
    if state is None or state.phase != "CHAT":
        raise AuthError("GROUP_CHAT_NOT_STARTED", "There is no active group chat", 409)
    room.chat_state = ChatLobbyState(expected_members=state.expected_members).model_dump(mode="json")
    for member, _, _ in _members(session, room):
        member.ready_profile_version = None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def list_rooms(session, user_id):
    account(session, user_id)
    rooms = session.scalars(
        select(GroupRoom)
        .join(GroupRoomMember, GroupRoomMember.group_id == GroupRoom.id)
        .where(GroupRoomMember.user_id == user_id, GroupRoom.status != "CLOSED")
        .order_by(GroupRoom.created_at.desc(), GroupRoom.id)
        .limit(100)
    ).all()
    return [_summary(room, user_id) for room in rooms]


def get_room(session, user_id, group_id):
    return _view(session, _room(session, group_id, user_id), user_id)


def rotate_invite(session, user_id, group_id):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_membership_open(room)
    invite = _new_invite(room)
    _changed(room)
    return invite


def revoke_invite(session, user_id, group_id):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_membership_open(room)
    room.invite_digest = None
    room.invite_expires_at = None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def join_room(session, user_id, invite_token):
    account(session, user_id)
    room = session.scalar(
        select(GroupRoom)
        .where(GroupRoom.invite_digest == token_digest(invite_token))
        .with_for_update()
    )
    if (
        room is None
        or room.status != "OPEN"
        or room.invite_expires_at is None
        or room.invite_expires_at <= datetime.now(UTC)
    ):
        raise _invalid_invite()
    chat = _chat_state(room)
    if chat is not None and chat.phase != "LOBBY":
        raise _invalid_invite()
    if session.get(GroupRoomMember, (room.id, user_id)) is None:
        capacity = chat.expected_members if chat else MAX_MEMBERS
        if len(_members(session, room)) >= capacity:
            raise AuthError("GROUP_FULL", "This group already has its expected participants", 409)
        lock_profile(session, user_id)
        session.add(_new_member(room, user_id))
        _changed(room)
        session.flush()
    return _view(session, room, user_id)


def update_settings(session, user_id, group_id, settings: RoomSettings):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_open(room)
    _ensure_manual(room)
    room.title = settings.title
    room.settings = settings.model_dump(mode="json")
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def update_member(session, user_id, group_id, request: MemberUpdate):
    room = _room(session, group_id, user_id, write=True)
    _ensure_open(room)
    _ensure_manual(room)
    profile = lock_profile(session, user_id)
    preferences = MemberPreferences.model_validate(request.model_dump(exclude={"ready"}))
    _, allergens, _ = _effective_preferences(preferences, profile)
    supported = set(session.scalars(select(Allergen.code)).all())
    if set(allergens) - supported:
        raise PolicyViolation("UNSUPPORTED_ALLERGEN", "Catalogue allergen coverage is insufficient")
    member = session.get(GroupRoomMember, (room.id, user_id))
    member.preferences = preferences.model_dump(mode="json")
    member.ready_profile_version = profile.version if request.ready else None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def remove_member(session, user_id, group_id, member_id):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_membership_open(room)
    if member_id == room.owner_id:
        raise AuthError("GROUP_OWNER_CANNOT_LEAVE", "Close the group instead", 409)
    member = session.get(GroupRoomMember, (room.id, member_id))
    if member is None:
        raise _not_found()
    session.delete(member)
    # A removed participant must not rejoin using the same shared link.
    room.invite_digest = None
    room.invite_expires_at = None
    _changed(room)
    session.flush()
    return _view(session, room, user_id)


def leave_room(session, user_id, group_id):
    room = _room(session, group_id, user_id, write=True)
    _ensure_open(room)
    if room.owner_id == user_id:
        raise AuthError("GROUP_OWNER_CANNOT_LEAVE", "Close the group instead", 409)
    state = _chat_state(room)
    if state is not None and state.phase == "CHAT":
        # A member may always withdraw from an unstaged order. This revokes the
        # active readiness snapshot and requires a new start with all members.
        room.chat_state = ChatLobbyState(expected_members=state.expected_members).model_dump(mode="json")
        room.invite_digest = None
        room.invite_expires_at = None
        for member, _, _ in _members(session, room):
            member.ready_profile_version = None
    session.delete(session.get(GroupRoomMember, (room.id, user_id)))
    _changed(room)
    session.flush()


def close_room(session, user_id, group_id):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    if room.status != "CLOSED":
        room.status = "CLOSED"
        room.invite_digest = None
        room.invite_expires_at = None
        _changed(room)
    session.flush()
    return _view(session, room, user_id)


def _profile_versions(rows):
    return {str(user.id): profile.version for _, user, profile in rows}


def _request_for_room(room, rows):
    if not 2 <= len(rows) <= MAX_MEMBERS:
        raise AuthError("GROUP_MEMBERS_REQUIRED", "A group needs 2 to 20 participants", 409)
    if not all(_ready(member, user, profile) for member, user, profile in rows):
        raise AuthError(
            "GROUP_NOT_READY", "Every member must confirm their current preferences", 409
        )
    participants = []
    for member, user, profile in rows:
        preferences = MemberPreferences.model_validate(member.preferences)
        diet, allergens, budget = _effective_preferences(preferences, profile)
        participants.append(
            GroupParticipant.model_validate(
                {
                    **preferences.model_dump(),
                    "participant_id": user.id.hex,
                    "diet": diet,
                    "allergens": allergens,
                    "budget": budget,
                }
            )
        )
    if sum(participant.quantity for participant in participants) > 100:
        raise PolicyViolation("CART_QUANTITY_LIMIT", "Group cannot order more than 100 servings")
    settings = RoomSettings.model_validate(room.settings)
    return GroupOrderRequest(
        participants=participants,
        budget=settings.budget,
        max_eta_minutes=settings.max_eta_minutes,
        split_mode=settings.split_mode,
    )


def plan_room(session, user_id, group_id):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_open(room)
    _ensure_manual(room)
    rows = _members(session, room, lock_profiles=True)
    request = _request_for_room(room, rows)
    _clear_plan(room)
    # Do not expose the underlying RC9A ticket: the membership-checked
    # collaborative apply route is the only consumer of this private ticket.
    result = plan_group_order(session, user_id, request)
    if result.status == "READY":
        token = secrets.token_urlsafe(32)
        room.plan_digest = token_digest(token)
        room.plan_expires_at = datetime.now(UTC) + timedelta(seconds=PLAN_TTL)
        room.plan_payload = {
            "version": room.version,
            "profile_versions": _profile_versions(rows),
            "inner_token": result.group_plan_token,
        }
        result = result.model_copy(update={"group_plan_token": token})
    session.flush()
    return result


def apply_room(session, user_id, group_id, token):
    room = _room(session, group_id, user_id, owner_only=True, write=True)
    _ensure_open(room)
    _ensure_manual(room)
    if (
        room.plan_digest is None
        or not secrets.compare_digest(room.plan_digest, token_digest(token))
        or room.plan_expires_at is None
        or room.plan_expires_at <= datetime.now(UTC)
        or room.plan_payload is None
        or room.plan_payload.get("version") != room.version
    ):
        raise _stale_plan()
    rows = _members(session, room, lock_profiles=True)
    if room.plan_payload.get("profile_versions") != _profile_versions(rows):
        raise _stale_plan()
    if not all(_ready(member, user, profile) for member, user, profile in rows):
        raise _stale_plan()
    # This rechecks RC9A's owner, cart version, current catalogue and policy
    # constraints. Any failure rolls back the entire room/cart transaction.
    result = apply_group_order(session, user_id, room.plan_payload["inner_token"])
    room.staged_result = result.model_dump(mode="json")
    room.status = "STAGED"
    room.invite_digest = None
    room.invite_expires_at = None
    _changed(room)
    session.flush()
    return result
