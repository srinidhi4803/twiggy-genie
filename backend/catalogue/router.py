from typing import Annotated

from fastapi import APIRouter, FastAPI, Path, Request
from fastapi.responses import JSONResponse

from backend.auth.router import Authenticated, Database
from backend.catalogue.options import router as options_router
from backend.catalogue.schemas import MenuResult, SearchFilters, SearchResult
from backend.catalogue.search import get_menu, search_restaurants
from backend.policies.constraints import PolicyViolation

router = APIRouter(prefix="/api/catalogue", tags=["Catalogue"])
router.include_router(options_router)


@router.post("/search", response_model=SearchResult)
def search(
    filters: SearchFilters,
    principal: Authenticated,
    session: Database,
):
    return search_restaurants(session, principal.user_id, filters)


@router.get("/restaurants/{restaurant_id}/menu", response_model=MenuResult)
def menu(
    restaurant_id: Annotated[str, Path(min_length=1, max_length=16)],
    principal: Authenticated,
    session: Database,
):
    return get_menu(session, principal.user_id, restaurant_id)


@router.post(
    "/restaurants/{restaurant_id}/menu/search",
    response_model=MenuResult,
)
def filtered_menu(
    restaurant_id: Annotated[str, Path(min_length=1, max_length=16)],
    filters: SearchFilters,
    principal: Authenticated,
    session: Database,
):
    return get_menu(session, principal.user_id, restaurant_id, filters)


async def policy_error_handler(_request: Request, exc: PolicyViolation):
    if exc.code in {
        "RESTAURANT_NOT_FOUND",
        "PROFILE_NOT_FOUND",
        "ORDER_NOT_FOUND",
    }:
        status = 404
    elif exc.code == "ORDER_CANNOT_CANCEL":
        status = 409
    else:
        status = 422

    return JSONResponse(
        status_code=status,
        content={
            "detail": {
                "code": exc.code,
                "message": exc.message,
            }
        },
    )


def install_catalogue_routes(app: FastAPI):
    app.include_router(router)
    app.add_exception_handler(PolicyViolation, policy_error_handler)
