from typing import Literal

from fastapi import APIRouter, FastAPI
from pydantic import BaseModel, ConfigDict, Field

from backend.auth.router import Authenticated, Database
from backend.cart.budget_approval import (
    CartBudgetQuote,
    CartChange,
    approve_cart_change,
    quote_cart_change,
)
from backend.cart.recommendations import (
    RecommendationCartRequest,
    resolve_recommendation,
)
from backend.cart.schemas import AddToCartRequest, CartView, UpdateCartRequest
from backend.cart.service import add_to_cart, update_cart, view_cart
from backend.group_orders.schemas import (
    GroupApplyRequest,
    GroupApplyResult,
    GroupOrderRequest,
    GroupPlan,
)
from backend.group_orders.service import apply_group_order, plan_group_order

router = APIRouter(prefix="/api/cart", tags=["Cart"])


@router.get("", response_model=CartView)
def read_cart(principal: Authenticated, session: Database):
    return view_cart(session, principal.user_id)


@router.post("/items", response_model=CartView)
def add_item(
    request: AddToCartRequest,
    principal: Authenticated,
    session: Database,
):
    result = add_to_cart(session, principal.user_id, request)
    session.commit()

    return result


@router.patch("", response_model=CartView)
def edit_cart(
    request: UpdateCartRequest,
    principal: Authenticated,
    session: Database,
):
    result = update_cart(session, principal.user_id, request)
    session.commit()

    return result


class CartChangeResponse(BaseModel):
    status: Literal["updated", "budget_required"]
    cart: CartView | None = None
    quote: CartBudgetQuote | None = None


class BudgetApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_token: str = Field(min_length=1, max_length=8192)
    choice: Literal["exact", "up_to_2000"]


@router.post("/change", response_model=CartChangeResponse)
def request_cart_change(
    request: CartChange,
    principal: Authenticated,
    session: Database,
):
    quote = quote_cart_change(session, principal.user_id, request)

    if quote is not None:
        session.commit()
        return CartChangeResponse(status="budget_required", quote=quote)

    arguments = {
        "dish_id": request.dish_id,
        "quantity": request.quantity,
        "expected_version": request.expected_version,
        "constraints": request.constraints,
    }

    if request.operation == "add":
        result = add_to_cart(
            session,
            principal.user_id,
            AddToCartRequest(**arguments),
        )
    else:
        result = update_cart(
            session,
            principal.user_id,
            UpdateCartRequest(
                operation="set_quantity",
                **arguments,
            ),
        )

    session.commit()
    return CartChangeResponse(status="updated", cart=result)


@router.post("/change/recommendation", response_model=CartChangeResponse)
def add_recommendation(
    request: RecommendationCartRequest,
    principal: Authenticated,
    session: Database,
):
    change = resolve_recommendation(
        session,
        principal.user_id,
        request,
    )

    return request_cart_change(change, principal, session)


@router.post("/change/approve", response_model=CartView)
def approve_change(
    request: BudgetApprovalRequest,
    principal: Authenticated,
    session: Database,
):
    result = approve_cart_change(
        session,
        principal.user_id,
        request.approval_token,
        request.choice,
    )

    session.commit()
    return result


@router.post("/group/plan", response_model=GroupPlan)
def plan_group(request: GroupOrderRequest, principal: Authenticated, session: Database):
    return plan_group_order(session, principal.user_id, request)


@router.post("/group/apply", response_model=GroupApplyResult)
def apply_group(request: GroupApplyRequest, principal: Authenticated, session: Database):
    result = apply_group_order(session, principal.user_id, request.group_plan_token)
    session.commit()
    return result


def install_cart_routes(app: FastAPI):
    app.include_router(router)
