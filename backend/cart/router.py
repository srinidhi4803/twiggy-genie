from fastapi import APIRouter, FastAPI

from backend.auth.router import Authenticated, Database
from backend.cart.schemas import AddToCartRequest, CartView, UpdateCartRequest
from backend.cart.service import add_to_cart, update_cart, view_cart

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


def install_cart_routes(app: FastAPI):
    app.include_router(router)
