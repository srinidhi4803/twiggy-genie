from datetime import datetime
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.cart.schemas import CartView
from backend.genie.api_schemas import TurnView
from backend.genie.consent import confirmation_is_current
from backend.genie.state import database_now
from backend.models import CheckoutConfirmation, GenieCheckout, GenieTurn, Order
from backend.models.genie import ACTIVE_CHECKOUT_STATES


class PublicPreview(BaseModel):
    expires_at: datetime
    cart: CartView
    city: str
    delivery_address: str
    requires_additional_approval: bool


class WorkspaceCheckout(BaseModel):
    checkout_id: UUID
    conversation_id: UUID
    status: str
    preview: PublicPreview


class RecentOrder(BaseModel):
    order_id: UUID
    restaurant_name: str
    status: str
    total_paise: int
    eta_minutes: int
    created_at: datetime


class WorkspaceView(BaseModel):
    checkout: WorkspaceCheckout | None
    running_turn: TurnView | None
    orders: list[RecentOrder]


def read_workspace(session: Session, user_id: UUID) -> WorkspaceView:
    running = session.scalar(
        select(GenieTurn).where(
            GenieTurn.user_id == user_id,
            GenieTurn.status == "RUNNING",
        )
    )

    record = session.scalar(
        select(GenieCheckout).where(
            GenieCheckout.user_id == user_id,
            GenieCheckout.status.in_(ACTIVE_CHECKOUT_STATES),
        )
    )

    checkout = None

    if record is not None:
        awaiting = record.status in {
            "AWAITING_CONFIRMATION",
            "AWAITING_HIGH_VALUE_CONFIRMATION",
        }

        current = not awaiting

        if awaiting:
            confirmation = session.get(
                CheckoutConfirmation,
                record.confirmation_digest,
            )

            current = (
                confirmation is not None
                and confirmation.user_id == user_id
                and record.expires_at > database_now(session)
                and confirmation_is_current(session, confirmation)
            )

        if current:
            checkout = WorkspaceCheckout(
                checkout_id=record.id,
                conversation_id=record.conversation_id,
                status=record.status,
                preview=PublicPreview.model_validate(record.preview),
            )

    orders = session.scalars(
        select(Order)
        .where(Order.user_id == user_id)
        .order_by(Order.created_at.desc(), Order.id)
        .limit(10)
    ).all()

    return WorkspaceView(
        checkout=checkout,
        running_turn=TurnView.model_validate(running) if running else None,
        orders=[
            RecentOrder(
                order_id=order.id,
                restaurant_name=order.restaurant_name,
                status=order.status,
                total_paise=order.total_paise,
                eta_minutes=order.eta_minutes,
                created_at=order.created_at,
            )
            for order in orders
        ],
    )
