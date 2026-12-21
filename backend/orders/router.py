from uuid import UUID

from fastapi import APIRouter, FastAPI, Response

from backend.auth.router import Authenticated, Database
from backend.orders.checkout import approve_high_value, place_order, preview_order
from backend.orders.lifecycle import cancel_order, track_order
from backend.orders.schemas import (
    ApprovalResponse,
    ConfirmationRequest,
    OrderView,
    PreviewOrderResponse,
)

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("/preview", response_model=PreviewOrderResponse)
def preview(
    response: Response,
    principal: Authenticated,
    session: Database,
):
    result = preview_order(session, principal.user_id)
    session.commit()

    response.headers["Cache-Control"] = "no-store"

    return result


@router.post("/place", response_model=OrderView)
def place(
    request: ConfirmationRequest,
    principal: Authenticated,
    session: Database,
):
    result = place_order(session, principal.user_id, request.confirmation_id)

    session.commit()

    return result


@router.post("/approve-high-value", response_model=ApprovalResponse)
def approve(
    request: ConfirmationRequest,
    principal: Authenticated,
    session: Database,
):
    result = approve_high_value(session, principal.user_id, request.confirmation_id)

    session.commit()

    return result


@router.get("/{order_id}", response_model=OrderView)
def track(
    order_id: UUID,
    response: Response,
    principal: Authenticated,
    session: Database,
):
    result = track_order(session, principal.user_id, order_id)

    response.headers["Cache-Control"] = "no-store"

    return result


@router.post("/{order_id}/cancel", response_model=OrderView)
def cancel(
    order_id: UUID,
    principal: Authenticated,
    session: Database,
):
    result = cancel_order(session, principal.user_id, order_id)

    session.commit()

    return result


def install_order_routes(app: FastAPI):
    app.include_router(router)
