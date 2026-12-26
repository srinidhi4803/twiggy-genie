"""Session-bound shared chat. Only an authenticated organizer can stage checkout."""
import re
from collections import Counter
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import selectinload

from backend.auth.security import AuthError
from backend.cart.schemas import CartConstraints
from backend.cart.service import (
    DIET_STRENGTH, Restrictions, authorize_order_budget, check_version,
    evaluate_state, lock_cart, merge_restrictions, read_cart_state,
    read_restrictions, save_state,
)
from backend.catalogue.search import eligible_candidates
from backend.catalogue.schemas import DishView, SearchFilters
from backend.collaborative_groups import service
from backend.collaborative_groups.chat_schemas import (
    ChatMessage, ChatOption, ChatPerson, ChatSelection, ChatView,
)
from backend.collaborative_groups.schemas import MemberPreferences, RoomSettings
from backend.group_orders.schemas import GroupAllocation, GroupApplyResult
from backend.models import Dish, Restaurant
from backend.policies.constraints import enforce_food_policy, enforce_eta
from backend.policies.eta import delivery_eta_minutes
from backend.policies.profile import policy_for_profile, authorized_cart_budget


def fail(code, message, status=409):
    raise AuthError(code, message, status)


def context(session, user_id, group_id, *, write=False, owner=False):
    room = service._room(session, group_id, user_id, owner_only=owner, write=write)
    state = service._chat_state(room)
    if state is None or state.phase != "CHAT":
        fail("GROUP_CHAT_NOT_STARTED", "Start the shared chat from the lobby first")
    if write:
        service._ensure_open(room)
    rows = service._members(session, room, lock_profiles=write)
    current = (
        len(rows) == state.expected_members
        and all(service._ready(m, u, p) for m, u, p in rows)
        and service._profile_versions(rows) == state.profile_versions
    )
    if write:
        if not current:
            fail("GROUP_PROFILE_CHANGED", "A profile changed. Organizer must reopen the lobby")
        service._validate_profile_allergens(session, [p for _, _, p in rows])
    return room, state, rows, current


def caps(rows):
    return {str(u.id): MemberPreferences.model_validate(m.preferences).budget * 100
            for m, u, _ in rows}


def totals(payload, rows, mode):
    amounts = {str(u.id): sum(i.dish.line_total_paise for i in payload.selections.get(str(u.id), []))
               for _, u, _ in rows}
    total = sum(amounts.values())
    if mode == "equal":
        base, remainder = divmod(total, len(rows))
        shares = {key: base + (index < remainder) for index, key in enumerate(amounts)}
    else:
        shares = amounts.copy()
    return amounts, shares, total


def validate_bill(payload, rows, settings):
    amounts, shares, total = totals(payload, rows, settings.split_mode)
    limits = caps(rows)
    if any(amounts[key] > limits[key] for key in amounts):
        fail("GROUP_PERSONAL_BUDGET_EXCEEDED", "A participant's selected food exceeds their personal budget", 422)
    if any(shares[key] > limits[key] for key in shares):
        fail("GROUP_PERSONAL_BUDGET_EXCEEDED", "A participant's bill share exceeds their personal budget", 422)
    if total > settings.budget * 100:
        fail("GROUP_BUDGET_EXCEEDED", "The combined selections exceed the group budget", 422)
    dishes = [i.dish for items in payload.selections.values() for i in items]
    if len({d.restaurant_id for d in dishes}) > 1:
        fail("GROUP_RESTAURANT_MISMATCH", "Choose from the group's selected restaurant", 422)
    if sum(d.quantity for d in dishes) > 100:
        fail("CART_QUANTITY_LIMIT", "The group may select at most 100 servings", 422)
    return total


def view(room, state, rows, user_id, current):
    settings = RoomSettings.model_validate(room.settings)
    payload = state.conversation
    amounts, shares, total = totals(payload, rows, settings.split_mode)
    budgets = caps(rows)
    people = [
        ChatPerson(user_id=u.id, items=payload.selections.get(str(u.id), []),
                   confirmed=str(u.id) in payload.confirmed, total_paise=amounts[str(u.id)],
                   share_paise=shares[str(u.id)],
                   budget_paise=budgets[str(u.id)] if u.id == user_id or room.owner_id == user_id else None)
        for _, u, _ in rows
    ]
    restaurant_id = next((i.dish.restaurant_id for p in people for i in p.items), None)
    return ChatView(version=room.version, started_at=state.started_at, messages=payload.messages,
                    people=people, group_budget_paise=settings.budget * 100, total_paise=total,
                    restaurant_id=restaurant_id, profiles_current=current, status=room.status,
                    all_confirmed=all(p.confirmed and p.items for p in people), placed_at=payload.placed_at)


def persist(session, room, state, rows, user_id):
    room.chat_state = state.model_dump(mode="json")
    service._changed(room)
    session.flush()
    return view(room, state, rows, user_id, True)


def get(session, user_id, group_id):
    room, state, rows, current = context(session, user_id, group_id)
    return view(room, state, rows, user_id, current)


def restrictions(rows, settings):
    d = max((p.diet for _, _, p in rows), key=DIET_STRENGTH.__getitem__)
    a = sorted({entry.allergen_code for _, _, p in rows for entry in p.allergens})
    return CartConstraints(diet=d, allergens=a, budget=settings.budget,
                           max_eta_minutes=settings.max_eta_minutes)


def suggestions(session, room, state, rows, user_id, request):
    settings = RoomSettings.model_validate(room.settings)
    shared = restrictions(rows, settings)
    amounts, _, total = totals(state.conversation, rows, settings.split_mode)
    allowance = min(caps(rows)[str(user_id)] - amounts[str(user_id)], settings.budget * 100 - total)
    if allowance <= 0:
        return [], "No remaining selection budget. Edit your existing choices first."
    # This is deliberately a bounded catalogue assistant, not a free-form agent.
    # Unrecognized constraints remain in the query and cannot silently broaden it.
    query = request.text.casefold().strip(" ?.!").strip()
    query = re.sub(r"^(?:@genie\s*[,!:]?\s*)", "", query)
    query = re.sub(r"^(?:please\s+)?(?:i(?:'d like| would like| want)|find(?: me)?|show(?: me)?|suggest|recommend|order|get me)\s+", "", query)
    query = re.sub(r"^(?:some|a|an)\s+", "", query)
    quantity = request.quantity
    match = re.match(r"^(\d{1,3})\s+(.+)$", query)
    if match:
        quantity, query = int(match.group(1)), match.group(2)
    if not 1 <= quantity <= 100:
        return [], "Choose a quantity between 1 and 100."
    if query in {"", "anything", "something", "food", "options", "menu"}:
        query = None
    if query and (len(query) > 120 or not re.search(r"\w", query)):
        return [], "Try a dish name or meal category, for example paneer biryani or dessert."
    restaurant = next((i.dish.restaurant_id for items in state.conversation.selections.values()
                       for i in items), None)
    candidates, _ = eligible_candidates(
        session, room.owner_id,
        SearchFilters(query=query, restaurant_id=restaurant, diet=shared.diet,
                      allergens=shared.allergens, max_eta_minutes=shared.max_eta_minutes,
                      quantity=quantity), price_quote=True,
    )
    options = []
    for candidate in candidates:
        if candidate.dish.line_total_paise > allowance:
            continue
        # Validate prospective aggregate and equal-share limits too.
        trial = state.conversation.model_copy(deep=True)
        items = trial.selections.setdefault(str(user_id), [])
        existing = next((i for i in items if i.dish.id == candidate.dish.id), None)
        if existing:
            continue  # quantity edits happen in the selection panel
        if len(items) >= 20:
            break
        items.append(ChatSelection(dish=candidate.dish, restaurant_name=candidate.restaurant.name))
        try:
            validate_bill(trial, rows, settings)
        except AuthError:
            continue
        options.append(ChatOption(dish=candidate.dish, restaurant_name=candidate.restaurant.name))
        if len(options) == 8:
            break
    return options, ("Here are matching catalogue options within the current group and personal limits."
                     if options else "No matching options within the current restaurant, budget and food restrictions. Try another dish or edit your choices.")


def send(session, user_id, group_id, request):
    room, state, rows, _ = context(session, user_id, group_id, write=True)
    if request.started_at != state.started_at:
        fail("STALE_GROUP_CHAT", "The chat session changed. Refresh first")
    messages = state.conversation.messages
    if any(m.sender_id == user_id and m.request_id == request.request_id for m in messages):
        return view(room, state, rows, user_id, True)
    if len(messages) + (2 if request.ask_genie else 1) > 200:
        fail("GROUP_CHAT_MESSAGE_LIMIT", "This chat reached its 200-message limit; selections remain available")
    now = datetime.now(UTC)
    messages.append(ChatMessage(id=uuid4(), sender_id=user_id, kind="member", text=request.text,
                                at=now, request_id=request.request_id))
    if request.ask_genie:
        session.execute(text("SELECT pg_advisory_xact_lock_shared(4102026)"))
        options, reply = suggestions(session, room, state, rows, user_id, request)
        messages.append(ChatMessage(id=uuid4(), sender_id=None, kind="genie", text=reply,
                                    at=now, options=options))
    return persist(session, room, state, rows, user_id)


def check_revision(room, expected):
    if room.version != expected:
        fail("STALE_GROUP_CHAT", "The group changed. Refresh and review the latest selections")


def load_items(session, room, rows, settings, items):
    if not items:
        return []
    session.execute(text("SELECT pg_advisory_xact_lock_shared(4102026)"))
    shared = restrictions(rows, settings)
    owner = next(p for _, u, p in rows if u.id == room.owner_id)
    effective = policy_for_profile(session, owner, requested_diet=shared.diet,
                                   requested_allergens=shared.allergens,
                                   max_eta_minutes=shared.max_eta_minutes, price_quote=True)
    records = {d.id: (d, r) for d, r in session.execute(
        select(Dish, Restaurant).join(Restaurant, Restaurant.id == Dish.restaurant_id)
        .options(selectinload(Dish.allergens)).where(Dish.id.in_([i.dish_id for i in items]))
    )}
    result = []
    for item in items:
        if item.dish_id not in records:
            fail("STALE_GROUP_PRICE", "A selected dish is no longer available")
        d, r = records[item.dish_id]
        if d.price_paise != item.expected_unit_price_paise:
            fail("STALE_GROUP_PRICE", "A selected dish price changed. Search and select again")
        allergens = sorted(a.code for a in d.allergens)
        enforce_food_policy(effective, restaurant_city=r.city, restaurant_open=r.is_open,
                            veg_type=d.veg_type, jain_friendly=d.jain_friendly, allergens=allergens)
        eta = delivery_eta_minutes(d.prep_minutes, r.latitude, r.longitude, owner.latitude, owner.longitude)
        enforce_eta(effective, eta)
        result.append(ChatSelection(restaurant_name=r.name, dish=DishView(
            id=d.id, restaurant_id=r.id, name=d.name, veg_type=d.veg_type,
            jain_friendly=d.jain_friendly, spice_level=d.spice_level, allergens=allergens,
            price_paise=d.price_paise, price_rupees=d.price_paise / 100,
            quantity=item.quantity, line_total_paise=d.price_paise * item.quantity,
            prep_minutes=d.prep_minutes, eta_minutes=eta, rating=d.rating)))
    return result


def choose(session, user_id, group_id, request):
    room, state, rows, _ = context(session, user_id, group_id, write=True)
    check_revision(room, request.expected_version)
    settings = RoomSettings.model_validate(room.settings)
    payload = state.conversation
    key = str(user_id)
    payload.selections[key] = load_items(session, room, rows, settings, request.items)
    validate_bill(payload, rows, settings)
    # Equal-share changes affect everyone's bill approval.
    payload.confirmed = [] if settings.split_mode == "equal" else [k for k in payload.confirmed if k != key]
    return persist(session, room, state, rows, user_id)


def ready(session, user_id, group_id, request):
    room, state, rows, _ = context(session, user_id, group_id, write=True)
    check_revision(room, request.expected_version)
    key = str(user_id)
    payload = state.conversation
    if request.ready and not payload.selections.get(key):
        fail("GROUP_CHOICES_REQUIRED", "Select food before confirming your choices", 422)
    payload.confirmed = [k for k in payload.confirmed if k != key]
    if request.ready:
        payload.confirmed.append(key)
    return persist(session, room, state, rows, user_id)


def stage(session, user_id, group_id, request):
    from backend.collaborative_groups.chat_schemas import ChoiceLine

    room, state, rows, _ = context(session, user_id, group_id, write=True, owner=True)
    check_revision(room, request.expected_version)
    settings = RoomSettings.model_validate(room.settings)
    payload = state.conversation
    if not all(str(u.id) in payload.confirmed and payload.selections.get(str(u.id)) for _, u, _ in rows):
        fail("GROUP_CHOICES_NOT_READY", "Every participant must confirm their own choices")
    profile = next(p for _, u, p in rows if u.id == user_id)
    cart, created = lock_cart(session, user_id, create=True)
    check_version(cart, created, request.expected_cart_version)
    if read_cart_state(session, cart):
        fail("GROUP_CART_NOT_EMPTY", "Review or clear your existing cart before staging the group")
    # Re-read each item from the current catalogue under the shared catalogue lock.
    for key, items in payload.selections.items():
        payload.selections[key] = load_items(session, room, rows, settings, [
            ChoiceLine(dish_id=i.dish.id, quantity=i.dish.quantity,
                       expected_unit_price_paise=i.dish.price_paise) for i in items])
    total = validate_bill(payload, rows, settings)
    if total != request.expected_total_paise:
        fail("STALE_GROUP_CHAT", "The bill changed; review the new total")
    existing = read_restrictions(session, cart) if not created else Restrictions()
    allowed = min(authorized_cart_budget(profile, cart),
                  existing.budget_paise if existing.budget_paise is not None else 2_147_483_600)
    if total > allowed:
        if not request.authorize_group_budget:
            fail("GROUP_BUDGET_APPROVAL_REQUIRED", "Organizer must explicitly authorize this group total", 422)
        # Exact reviewed total, rounded up to the existing whole-rupee grant unit.
        authorize_order_budget(session, user_id, (total + 99) // 100, cart.version)
        existing = read_restrictions(session, cart)
        created = False
    merged = merge_restrictions(existing, restrictions(rows, settings))
    quantities = Counter()
    allocations = []
    _, shares, _ = totals(payload, rows, settings.split_mode)
    for _, user, _ in rows:
        key = str(user.id)
        for index, item in enumerate(payload.selections[key]):
            quantities[item.dish.id] += item.dish.quantity
            share = item.dish.line_total_paise if settings.split_mode == "by_item" else (shares[key] if index == 0 else 0)
            allocations.append(GroupAllocation(participant_id=user.id.hex, dish=item.dish, share_paise=share))
    result = evaluate_state(session, profile, cart, dict(quantities), merged, strict=True)
    if result.total_paise != total:
        fail("STALE_GROUP_PRICE", "Catalogue price changed; review selections again")
    saved = save_state(session, cart, dict(quantities), merged, result, created=created)
    applied = GroupApplyResult(cart=saved, allocations=allocations, split_mode=settings.split_mode,
                               message="Group staged in organizer cart. Separate checkout confirmation is required.")
    room.staged_result = applied.model_dump(mode="json")
    room.status = "STAGED"
    persist(session, room, state, rows, user_id)
    return applied
