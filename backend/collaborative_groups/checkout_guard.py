"""Bind an exact staged group cart to the approved participant/profile snapshot.

Acquire participant profile locks in UUID order BEFORE the owner's cart lock,
matching group staging. A modified cart is no longer the approved group bill.
"""
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from backend.cart.service import lock_profile
from backend.models import Cart, GroupRoom, GroupRoomMember, User
from backend.policies.constraints import PolicyViolation


def staged_room(session, user_id, cart_id, version):
    if cart_id is None:
        return None
    return session.scalar(
        select(GroupRoom).where(
            GroupRoom.owner_id == user_id,
            GroupRoom.status.in_(["STAGED", "CLOSED"]),
            GroupRoom.chat_state.is_not(None),
            GroupRoom.staged_result["cart"]["cart_id"].as_string() == str(cart_id),
            GroupRoom.staged_result["cart"]["version"].as_integer() == version,
        )
    )


def lock_checkout_profiles(session, user_id):
    cart = session.execute(select(Cart.id, Cart.version).where(Cart.user_id == user_id)).first()
    room = staged_room(session, user_id, cart.id, cart.version) if cart else None
    versions = room.chat_state["profile_versions"] if room else {}
    ids = {user_id, *(UUID(key) for key in versions)}
    try:
        profiles = {str(uid): lock_profile(session, uid) for uid in sorted(ids)}
    except PolicyViolation:
        if room:
            raise PolicyViolation("STALE_GROUP_CHECKOUT", "A group participant profile is unavailable; clear and rebuild the group") from None
        raise
    session.info["group_checkout_room"] = room.id if room else None
    session.info["group_checkout_profiles"] = profiles
    return profiles[str(user_id)]


def validate_staged_checkout(session, profile, cart, result):
    room = staged_room(session, profile.user_id, cart.id, cart.version)
    if room is None:
        return None
    if session.info.get("group_checkout_room") != room.id:
        raise PolicyViolation("STALE_GROUP_CHECKOUT", "The group cart changed during checkout; preview again")
    versions = room.chat_state["profile_versions"]
    profiles = session.info.get("group_checkout_profiles", {})
    members = set(session.scalars(select(GroupRoomMember.user_id).where(GroupRoomMember.group_id == room.id)))
    if members != {UUID(key) for key in versions} or any(
        key not in profiles or profiles[key].version != version
        or (user := session.get(User, UUID(key))) is None or not user.is_active
        for key, version in versions.items()
    ):
        raise PolicyViolation("STALE_GROUP_CHECKOUT", "A group participant changed their profile; clear the cart and create a new group")
    staged = room.staged_result["cart"]
    if (result.total_paise != staged["total_paise"]
            or result.eta_minutes != staged["eta_minutes"]
            or [i.model_dump(mode="json") for i in result.items] != staged["items"]):
        raise PolicyViolation("STALE_GROUP_CHECKOUT", "The reviewed group prices or delivery details changed; clear and rebuild the group")
    return room


def mark_placed(session, room_id, placed_at: datetime):
    if room_id is None:
        return
    room = session.scalar(select(GroupRoom).where(GroupRoom.id == UUID(room_id)).with_for_update().execution_options(populate_existing=True))
    if room is not None:
        state = dict(room.chat_state)
        conversation = dict(state["conversation"])
        conversation["placed_at"] = placed_at.isoformat()
        state["conversation"] = conversation
        room.chat_state = state
        room.version += 1
