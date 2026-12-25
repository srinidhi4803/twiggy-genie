"""Group preview and atomic cart staging using existing commerce policy."""

import hashlib
import hmac
import json
from base64 import urlsafe_b64encode
from collections import Counter
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.cart.schemas import CartConstraints
from backend.cart.service import (
    DIET_STRENGTH,
    Restrictions,
    check_version,
    evaluate_state,
    lock_cart,
    lock_profile,
    merge_restrictions,
    read_cart_state,
    read_restrictions,
    save_state,
)
from backend.catalogue.query_normalization import normalize_generic_filters
from backend.catalogue.schemas import SearchFilters
from backend.catalogue.search import constraints_to_carry, eligible_candidates, restaurant_view
from backend.config import get_settings
from backend.group_orders.planner import Offer, choose_plan
from backend.group_orders.schemas import (
    GroupAllocation,
    GroupApplyResult,
    GroupOrderRequest,
    GroupPlan,
    GroupTicket,
)
from backend.policies.constraints import PolicyViolation, requires_additional_approval
from backend.policies.profile import policy_for_profile

PLAN_TTL = 300


def group_cipher():
    secret = get_settings().genie_confirmation_key
    if secret is None:
        raise PolicyViolation("GROUP_PLAN_UNAVAILABLE", "Group plan staging is unavailable")
    key = hmac.digest(secret.get_secret_value().encode("utf-8"), b"twiggy/group-order/v1", "sha256")
    return Fernet(urlsafe_b64encode(key))


def _fingerprint(plan: GroupPlan) -> str:
    data = plan.model_dump(mode="json", exclude={"group_plan_token", "expires_in_seconds"})
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _make_plan(session, user_id, profile, cart, request):
    # Match the cart service's shared catalogue lock. Profile/cart locks have
    # already been taken by the caller in their usual order.
    session.execute(text("SELECT pg_advisory_xact_lock_shared(4102026)"))

    participant_filters = [
        normalize_generic_filters(
            SearchFilters(
                dish_query=person.dish_query,
                meal_type=person.meal_type,
                diet=person.diet,
                allergens=person.allergens,
                quantity=person.quantity,
                budget=person.budget,
                spice_min=person.spice_min,
                spice_max=person.spice_max,
            )
        )
        for person in request.participants
    ]
    # This is deliberately a common-safe shared cart, not isolated kitchens
    # or separate per-person checkout. Never weaken the host profile.
    diets = [filters.diet for filters in participant_filters if filters.diet is not None]
    if request.diet is not None:
        diets.append(request.diet)
    diet = max(diets, key=DIET_STRENGTH.__getitem__) if diets else None
    exclusions = sorted(
        set(request.allergens).union(*(set(f.allergens) for f in participant_filters))
    )
    requested_budget = request.budget * 100 if request.budget is not None else None
    effective = policy_for_profile(
        session,
        profile,
        requested_diet=diet,
        requested_allergens=exclusions,
        requested_budget_paise=requested_budget,
        max_eta_minutes=request.max_eta_minutes,
        respect_cart=True,
    )
    common = {
        "participant_count": len(request.participants),
        "split_mode": request.split_mode,
        "effective_budget_paise": effective.budget_paise,
        "requested_budget_paise": requested_budget,
        "cart_version": cart.version if cart else 0,
    }
    if cart is not None and read_cart_state(session, cart):
        return GroupPlan(
            **common,
            status="CART_NOT_EMPTY",
            message="Review or clear the existing cart yourself before planning a group order.",
        )

    carry = constraints_to_carry(effective)
    constraints = CartConstraints.model_validate(carry.model_dump())
    # A higher explicitly requested cap is a price quote, not authorization.
    # Evaluate it only to distinguish insufficient budget from no eligible plan.
    quote_cap = requested_budget if requested_budget is not None else effective.budget_paise
    ceilings = {
        person.participant_id: person.budget * 100 if person.budget is not None else None
        for person in request.participants
    }
    offers = {}
    candidates_by_person = {}
    for person, filters in zip(request.participants, participant_filters, strict=True):
        combined = filters.model_copy(
            update={
                "diet": carry.diet,
                "allergens": carry.allergens,
                "restaurant_id": request.restaurant_id,
                "restaurant_name": request.restaurant_name,
                "cuisine": request.cuisine,
                "max_eta_minutes": carry.max_eta_minutes,
                "respect_cart": True,
            }
        )
        candidates, _ = eligible_candidates(session, user_id, combined, price_quote=True)
        max_item_cost = min(quote_cap, ceilings[person.participant_id] or quote_cap)
        candidates = [
            candidate
            for candidate in candidates
            if candidate.dish.line_total_paise <= max_item_cost
        ]
        candidates_by_person[person.participant_id] = {
            candidate.dish.id: candidate for candidate in candidates
        }
        offers[person.participant_id] = [
            Offer(
                restaurant_id=candidate.restaurant.id,
                dish_id=candidate.dish.id,
                total_paise=candidate.dish.line_total_paise,
                eta_minutes=candidate.dish.eta_minutes,
                rating=candidate.dish.rating,
            )
            for candidate in candidates
        ]

    selection = choose_plan(offers, ceilings, budget_paise=quote_cap, split_mode=request.split_mode)
    if selection is None:
        return GroupPlan(
            **common,
            status="NO_FEASIBLE_PLAN",
            message=(
                "No complete single-restaurant plan meets every participant's food, "
                "shared safety restrictions, budget and delivery requirements. "
                "No cart changes were made."
            ),
        )
    if selection.total_paise > effective.budget_paise:
        return GroupPlan(
            **common,
            status="BUDGET_APPROVAL_REQUIRED",
            minimum_required_paise=selection.total_paise,
            message=(
                "A complete plan is possible only above the currently authorized budget. "
                "Use a trusted account budget change or choose a lower-cost group request. "
                "No cart changes or approvals were made."
            ),
        )

    allocations = []
    restaurant = None
    for participant, offer, share in zip(
        request.participants, selection.offers, selection.shares_paise, strict=True
    ):
        candidate = candidates_by_person[participant.participant_id][offer.dish_id]
        restaurant = restaurant_view(candidate.restaurant)
        allocations.append(
            GroupAllocation(
                participant_id=participant.participant_id, dish=candidate.dish, share_paise=share
            )
        )

    return GroupPlan(
        **common,
        status="READY",
        message=(
            "Review the group allocation and bill split. Stage it only with the organizer's "
            "agreement; checkout and any separate high-value approval remain required."
        ),
        restaurant=restaurant,
        allocations=allocations,
        total_paise=selection.total_paise,
        eta_minutes=selection.eta_minutes,
        constraints_to_carry=constraints,
        requires_additional_approval=requires_additional_approval(selection.total_paise),
    )


def plan_group_order(session: Session, user_id: UUID, request: GroupOrderRequest) -> GroupPlan:
    profile = lock_profile(session, user_id, read_only=True)
    cart, _ = lock_cart(session, user_id, read_only=True)
    plan = _make_plan(session, user_id, profile, cart, request)
    if plan.status != "READY":
        return plan

    ticket = GroupTicket(
        kind="group-order-v1",
        user_id=user_id,
        cart_id=cart.id if cart else None,
        cart_version=plan.cart_version,
        profile_version=profile.version,
        request=request,
        plan_hash=_fingerprint(plan),
    )
    token = group_cipher().encrypt(ticket.model_dump_json().encode("utf-8")).decode("ascii")
    return plan.model_copy(update={"group_plan_token": token, "expires_in_seconds": PLAN_TTL})


def apply_group_order(session: Session, user_id: UUID, group_plan_token: str) -> GroupApplyResult:
    try:
        ticket = GroupTicket.model_validate_json(
            group_cipher().decrypt(group_plan_token.encode("ascii"), ttl=PLAN_TTL)
        )
    except (InvalidToken, ValueError):
        raise PolicyViolation("INVALID_GROUP_PLAN", "Group plan is invalid or expired") from None

    if ticket.user_id != user_id:
        raise PolicyViolation("INVALID_GROUP_PLAN", "Group plan is invalid or expired")

    profile = lock_profile(session, user_id)
    cart, _ = lock_cart(session, user_id)
    if (
        profile.version != ticket.profile_version
        or (cart.id if cart else None) != ticket.cart_id
        or (cart.version if cart else 0) != ticket.cart_version
        or (cart is not None and read_cart_state(session, cart))
    ):
        raise PolicyViolation(
            "STALE_GROUP_PLAN", "Cart or profile changed; plan the group order again"
        )

    current = _make_plan(session, user_id, profile, cart, ticket.request)
    if (
        current.status != "READY"
        or _fingerprint(current) != ticket.plan_hash
        or current.constraints_to_carry is None
    ):
        raise PolicyViolation("STALE_GROUP_PLAN", "Group plan changed; review a new plan")

    cart, created = lock_cart(session, user_id, create=True)
    check_version(cart, created, ticket.cart_version)
    state = Counter()
    for allocation in current.allocations:
        state[allocation.dish.id] += allocation.dish.quantity
    restrictions = merge_restrictions(
        read_restrictions(session, cart) if not created else Restrictions(),
        current.constraints_to_carry,
    )
    result = evaluate_state(session, profile, cart, dict(state), restrictions, strict=True)
    if result.total_paise != current.total_paise or result.eta_minutes != current.eta_minutes:
        raise PolicyViolation("STALE_GROUP_PLAN", "Group price or ETA changed; review a new plan")

    saved = save_state(session, cart, dict(state), restrictions, result, created=created)
    return GroupApplyResult(
        cart=saved,
        allocations=current.allocations,
        split_mode=current.split_mode,
        message=(
            "Group order staged in the cart. Bill shares describe this cart version only. "
            "Preview checkout and wait for explicit customer approval. "
            "Any later cart edit invalidates this split."
        ),
    )
