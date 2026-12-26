import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.auth.security import token_digest
from backend.cart.service import (
    Restrictions,
    evaluate_state,
    lock_cart,
    read_cart_state,
    read_restrictions,
    save_state,
)
from backend.collaborative_groups.checkout_guard import (
    lock_checkout_profiles,
    mark_placed,
    validate_staged_checkout,
)
from backend.models import CheckoutConfirmation, Order, OrderEvent, OrderItem
from backend.orders.schemas import (
    ApprovalResponse,
    OrderEventView,
    OrderItemView,
    OrderView,
    PreviewOrderResponse,
)
from backend.policies.constraints import PolicyViolation

CONFIRMATION_TTL = timedelta(minutes=5)
INITIAL_TRANSITION_DELAY = timedelta(seconds=5)


def snapshot_hash(snapshot: dict) -> str:
    canonical = json.dumps(
        snapshot,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )

    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def locked_checkout_context(session: Session, user_id: UUID):
    profile = lock_checkout_profiles(session, user_id)
    cart, _ = lock_cart(session, user_id)

    return profile, cart


def current_snapshot(session, profile, cart):
    if cart is None:
        raise PolicyViolation("CART_EMPTY", "Cart is empty")

    state = read_cart_state(session, cart)
    restrictions = read_restrictions(session, cart)

    if not state:
        raise PolicyViolation("CART_EMPTY", "Cart is empty")

    result = evaluate_state(session, profile, cart, state, restrictions, strict=True)

    if not result.checkout_eligible:
        raise PolicyViolation(
            "CHECKOUT_BLOCKED",
            "Cart is not eligible for checkout",
        )

    group_room = validate_staged_checkout(session, profile, cart, result)
    snapshot = {
        "user_id": str(profile.user_id),
        "cart_id": str(cart.id),
        "cart_version": cart.version,
        "profile_version": profile.version,
        "restaurant_id": result.restaurant.id,
        "restaurant_name": result.restaurant.name,
        "city": profile.city,
        "delivery_address": profile.address_line,
        "latitude": profile.latitude,
        "longitude": profile.longitude,
        "profile_diet": profile.diet,
        "profile_allergens": sorted(item.allergen_code for item in profile.allergens),
        "requested_diet": restrictions.diet,
        "requested_budget_paise": restrictions.budget_paise,
        "requested_allergens": sorted(restrictions.allergens),
        "max_eta_minutes": restrictions.max_eta_minutes,
        "budget_paise": result.budget_paise,
        "total_paise": result.total_paise,
        "eta_minutes": result.eta_minutes,
        "items": [item.model_dump(mode="json") for item in result.items],
    }

    if group_room is not None:
        snapshot["group_room_id"] = str(group_room.id)

    return result, snapshot


def preview_order(session: Session, user_id: UUID):
    profile, cart = locked_checkout_context(session, user_id)
    result, snapshot = current_snapshot(session, profile, cart)

    now = datetime.now(UTC)
    expires_at = now + CONFIRMATION_TTL

    confirmation_id = secrets.token_urlsafe(32)

    confirmation = CheckoutConfirmation(
        token_digest=token_digest(confirmation_id),
        user_id=user_id,
        cart_id=cart.id,
        cart_version=cart.version,
        profile_version=profile.version,
        snapshot_hash=snapshot_hash(snapshot),
        snapshot=snapshot,
        total_paise=result.total_paise,
        requires_high_value_approval=result.requires_additional_approval,
        created_at=now,
        expires_at=expires_at,
    )

    session.add(confirmation)
    session.flush()

    return PreviewOrderResponse(
        confirmation_id=confirmation_id,
        expires_at=expires_at,
        cart=result,
        city=profile.city,
        delivery_address=profile.address_line,
        requires_additional_approval=(confirmation.requires_high_value_approval),
    )


def lock_confirmation(session, user_id, cart, confirmation_id):
    if cart is None or not re.fullmatch(r"[A-Za-z0-9_-]{43}", confirmation_id):
        raise PolicyViolation(
            "INVALID_CONFIRMATION",
            "Invalid checkout confirmation",
        )

    confirmation = session.scalar(
        select(CheckoutConfirmation)
        .where(
            CheckoutConfirmation.token_digest == token_digest(confirmation_id),
            CheckoutConfirmation.user_id == user_id,
            CheckoutConfirmation.cart_id == cart.id,
        )
        .with_for_update()
    )

    if confirmation is None:
        raise PolicyViolation(
            "INVALID_CONFIRMATION",
            "Invalid checkout confirmation",
        )

    return confirmation


def ensure_unexpired(confirmation):
    if datetime.now(UTC) >= confirmation.expires_at:
        raise PolicyViolation(
            "CONFIRMATION_EXPIRED",
            "Checkout confirmation has expired. Preview again",
        )


def validate_confirmation(session, profile, cart, confirmation):
    ensure_unexpired(confirmation)

    if confirmation.cart_version != cart.version or confirmation.profile_version != profile.version:
        raise PolicyViolation(
            "STALE_CONFIRMATION",
            "Cart or user profile changed. Preview again",
        )

    result, snapshot = current_snapshot(session, profile, cart)

    if not secrets.compare_digest(
        confirmation.snapshot_hash,
        snapshot_hash(snapshot),
    ):
        raise PolicyViolation(
            "STALE_CONFIRMATION",
            "Checkout details changed. Preview again",
        )

    ensure_unexpired(confirmation)

    return result, snapshot


def approve_high_value(
    session: Session,
    user_id: UUID,
    confirmation_id: str,
) -> ApprovalResponse:
    profile, cart = locked_checkout_context(session, user_id)

    confirmation = lock_confirmation(session, user_id, cart, confirmation_id)

    if confirmation.consumed_at is not None:
        raise PolicyViolation(
            "CONFIRMATION_ALREADY_USED",
            "Confirmation has already been consumed",
        )

    validate_confirmation(session, profile, cart, confirmation)

    if not confirmation.requires_high_value_approval:
        raise PolicyViolation(
            "APPROVAL_NOT_REQUIRED",
            "Additional approval is not required",
        )

    if confirmation.approved_at is None:
        confirmation.approved_at = datetime.now(UTC)
        session.flush()

    return ApprovalResponse(
        approved=True,
        expires_at=confirmation.expires_at,
    )


def order_view(session: Session, order: Order, *, replayed=False):
    items = session.scalars(
        select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.dish_id)
    ).all()

    events = session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.occurred_at)
    ).all()

    return OrderView(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant_name,
        status=order.status,
        total_paise=order.total_paise,
        total_rupees=order.total_paise / 100,
        eta_minutes=order.eta_minutes,
        city=order.city,
        delivery_address=order.delivery_address,
        created_at=order.created_at,
        items=[
            OrderItemView(
                dish_id=item.dish_id,
                name=item.dish_name,
                quantity=item.quantity,
                unit_price_paise=item.unit_price_paise,
                line_total_paise=item.line_total_paise,
                veg_type=item.veg_type,
                jain_friendly=item.jain_friendly,
                allergens=item.allergens,
            )
            for item in items
        ],
        timeline=[
            OrderEventView(
                status=event.status,
                occurred_at=event.occurred_at,
            )
            for event in events
        ],
        replayed=replayed,
    )


def place_order(
    session: Session,
    user_id: UUID,
    confirmation_id: str,
) -> OrderView:
    profile, cart = locked_checkout_context(session, user_id)

    confirmation = lock_confirmation(session, user_id, cart, confirmation_id)

    ensure_unexpired(confirmation)

    # Safe retries return the existing order, never a second order.
    if confirmation.consumed_at is not None:
        existing = session.scalar(
            select(Order)
            .where(
                Order.confirmation_digest == confirmation.token_digest,
                Order.user_id == user_id,
            )
            .with_for_update(read=True)
        )

        if existing is None:
            raise PolicyViolation(
                "CONFIRMATION_ALREADY_USED",
                "Confirmation has already been consumed",
            )

        return order_view(session, existing, replayed=True)

    result, snapshot = validate_confirmation(session, profile, cart, confirmation)

    if confirmation.requires_high_value_approval and confirmation.approved_at is None:
        raise PolicyViolation(
            "HIGH_VALUE_APPROVAL_REQUIRED",
            "Additional user approval is required for orders above INR 2000",
        )

    ensure_unexpired(confirmation)
    now = datetime.now(UTC)

    order = Order(
        user_id=user_id,
        confirmation_digest=confirmation.token_digest,
        restaurant_id=snapshot["restaurant_id"],
        restaurant_name=snapshot["restaurant_name"],
        status="PLACED",
        total_paise=result.total_paise,
        eta_minutes=result.eta_minutes,
        city=profile.city,
        delivery_address=profile.address_line,
        latitude=profile.latitude,
        longitude=profile.longitude,
        created_at=now,
        updated_at=now,
        next_transition_at=now + INITIAL_TRANSITION_DELAY,
    )

    session.add(order)
    session.flush()

    session.add_all(
        [
            OrderItem(
                order_id=order.id,
                dish_id=item.dish_id,
                dish_name=item.name,
                quantity=item.quantity,
                unit_price_paise=item.unit_price_paise,
                line_total_paise=item.line_total_paise,
                veg_type=item.veg_type,
                jain_friendly=item.jain_friendly,
                allergens=item.allergens,
            )
            for item in result.items
        ]
    )

    session.add(
        OrderEvent(
            order_id=order.id,
            status="PLACED",
            occurred_at=now,
        )
    )

    confirmation.consumed_at = now
    mark_placed(session, snapshot.get("group_room_id"), now)

    session.flush()

    # Clear the cart in the same transaction as order creation.
    empty = evaluate_state(
        session,
        profile,
        cart,
        {},
        Restrictions(),
        strict=False,
    )

    save_state(
        session,
        cart,
        {},
        Restrictions(),
        empty,
        created=False,
    )

    session.flush()

    return order_view(session, order)
