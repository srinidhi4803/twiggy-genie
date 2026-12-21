from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models import Order, OrderEvent
from backend.orders.checkout import order_view
from backend.policies.constraints import PolicyViolation

TRANSITIONS = {
    "PLACED": ("ACCEPTED", timedelta(seconds=5)),
    "ACCEPTED": ("PREPARING", timedelta(seconds=8)),
    "PREPARING": ("OUT_FOR_DELIVERY", timedelta(seconds=12)),
    "OUT_FOR_DELIVERY": ("DELIVERED", None),
}

CANCELLABLE = {"PLACED", "ACCEPTED"}


def advance_order(session: Session, order: Order, now: datetime) -> int:
    transitions = 0

    # Catch up on missed transitions after a worker restart.
    while (
        order.status in TRANSITIONS
        and order.next_transition_at is not None
        and order.next_transition_at <= now
    ):
        scheduled_at = order.next_transition_at

        next_status, delay = TRANSITIONS[order.status]

        order.status = next_status
        order.updated_at = now

        order.next_transition_at = scheduled_at + delay if delay is not None else None

        session.add(
            OrderEvent(
                order_id=order.id,
                status=next_status,
                occurred_at=scheduled_at,
            )
        )

        transitions += 1

    return transitions


def advance_due_orders(
    session: Session,
    *,
    now: datetime | None = None,
    batch_size: int = 100,
):
    now = now or datetime.now(UTC)

    if not 1 <= batch_size <= 500:
        raise ValueError("Invalid worker batch size")

    orders = session.scalars(
        select(Order)
        .where(
            Order.status.in_(list(TRANSITIONS)),
            Order.next_transition_at <= now,
        )
        .order_by(Order.next_transition_at, Order.id)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    ).all()

    transition_count = sum(advance_order(session, order, now) for order in orders)

    session.flush()

    return {
        "orders_processed": len(orders),
        "transitions_applied": transition_count,
    }


def owned_order(
    session: Session,
    user_id: UUID,
    order_id: UUID,
    *,
    read_only: bool,
):
    order = session.scalar(
        select(Order)
        .where(
            Order.id == order_id,
            Order.user_id == user_id,
        )
        .with_for_update(read=read_only)
    )

    if order is None:
        raise PolicyViolation(
            "ORDER_NOT_FOUND",
            "Order not found",
        )

    return order


def track_order(session: Session, user_id: UUID, order_id: UUID):
    order = owned_order(session, user_id, order_id, read_only=True)

    return order_view(session, order)


def cancel_order(session: Session, user_id: UUID, order_id: UUID):
    order = owned_order(session, user_id, order_id, read_only=False)

    if order.status == "CANCELLED":
        return order_view(session, order)

    now = datetime.now(UTC)

    # A delayed worker must not extend the cancellation window.
    advance_order(session, order, now)

    if order.status not in CANCELLABLE:
        raise PolicyViolation(
            "ORDER_CANNOT_CANCEL",
            "Order can no longer be cancelled",
        )

    order.status = "CANCELLED"
    order.next_transition_at = None
    order.updated_at = now

    session.add(
        OrderEvent(
            order_id=order.id,
            status="CANCELLED",
            occurred_at=now,
        )
    )

    session.flush()

    return order_view(session, order)
