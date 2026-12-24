from typing import Annotated, Literal
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from backend.auth.schemas import Diet
from backend.cart import service as cart_service
from backend.cart.schemas import (
    AddToCartRequest,
    CartConstraints,
    CartView,
    UpdateCartRequest,
)
from backend.catalogue import search as catalogue_service
from backend.catalogue.categories import MealType
from backend.catalogue.schemas import MenuResult, SearchFilters, SearchResult
from backend.mcp.execution import execute_tool
from backend.orders import checkout, lifecycle
from backend.orders.schemas import OrderView, PreviewOrderResponse

Money = Annotated[int, Field(strict=True, gt=0, le=21_474_836)]
Quantity = Annotated[int, Field(strict=True, ge=1, le=100)]
Identifier = Annotated[str, Field(min_length=1, max_length=16)]
Rating = Annotated[float, Field(ge=0, le=5)]
Spice = Annotated[int, Field(strict=True, ge=0, le=5)]
ETA = Annotated[int, Field(strict=True, gt=0, le=240)]
Version = Annotated[int, Field(strict=True, ge=0)]

ConfirmationID = Annotated[
    str,
    Field(
        min_length=43,
        max_length=43,
        pattern=r"^[A-Za-z0-9_-]+$",
    ),
]

Allergens = Annotated[list[str], Field(max_length=32)]


def validate_input(model, values):
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
            for error in exc.errors(
                include_input=False,
                include_context=False,
                include_url=False,
            )
        )

        raise ToolError(f"INVALID_ARGUMENTS: {details}") from None


def read_only():
    return ToolAnnotations(
        read_only_hint=True,
        open_world_hint=False,
    )


def mutation(*, destructive=False, idempotent=False):
    return ToolAnnotations(
        read_only_hint=False,
        destructive_hint=destructive,
        idempotent_hint=idempotent,
        open_world_hint=False,
    )


def register_commerce_tools(server: MCPServer):

    @server.tool(
        annotations=read_only(),
        structured_output=True,
    )
    async def search_restaurants(
        query: Annotated[str, Field(min_length=1, max_length=120)] | None = None,
        restaurant_id: Identifier | None = None,
        restaurant_name: Annotated[str, Field(min_length=1, max_length=160)] | None = None,
        cuisine: Annotated[str, Field(min_length=1, max_length=100)] | None = None,
        meal_type: MealType | None = None,
        diet: Diet | None = None,
        allergens: Allergens | None = None,
        budget: Money | None = None,
        max_price: Money | None = None,
        min_rating: Rating | None = None,
        min_dish_rating: Rating | None = None,
        max_eta_minutes: ETA | None = None,
        spice_min: Spice | None = None,
        spice_max: Spice | None = None,
        quantity: Quantity = 1,
        limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 10,
        dishes_per_restaurant: Annotated[int, Field(strict=True, ge=1, le=25)] = 5,
        sort: Literal["relevance", "rating", "price", "eta", "nearest"] = "relevance",
    ) -> SearchResult:
        """Find eligible restaurants and dishes in the user's delivery city.

        Query matches dish, restaurant or cuisine names.
        Meal type filters dishes by their catalogue category.
        Restaurant name is an exact case-insensitive filter in the delivery city.
        Requested restaurant status distinguishes missing, closed and ineligible results.
        Nearest sorting uses geographic distance, not delivery ETA.
        Budget is the total in INR for the requested quantity.
        Max price is the per-unit price in INR.
        Allergens are additional exclusions.
        Dietary, allergy and budget restrictions in the profile cannot
        be relaxed through these filters.
        Spice level ranges from 0 to 5.
        ETA includes preparation and estimated delivery travel.
        """

        filters = validate_input(
            SearchFilters,
            locals() | {"allergens": allergens or []},
        )

        return await execute_tool(
            catalogue_service.search_restaurants,
            filters,
        )

    @server.tool(
        annotations=read_only(),
        structured_output=True,
    )
    async def get_menu(
        restaurant_id: Identifier,
        filters: SearchFilters | None = None,
    ) -> MenuResult:
        """Read eligible menu dishes from a restaurant.

        Use the restaurant ID returned by search_restaurants.
        The optional filters further restrict eligible dishes.
        """

        return await execute_tool(
            catalogue_service.get_menu,
            restaurant_id,
            filters,
        )

    @server.tool(
        annotations=mutation(),
        structured_output=True,
    )
    async def add_to_cart(
        dish_id: Identifier,
        quantity: Quantity = 1,
        expected_version: Version | None = None,
        constraints: CartConstraints | None = None,
    ) -> CartView:
        """Add a known dish to the authenticated user's cart.

        Quantity is additive, not a replacement of the existing quantity.
        Carry forward any additional budget, diet, allergen or ETA
        restrictions from the user's request using constraints.
        Use update_cart to change an existing quantity.
        """

        request = validate_input(AddToCartRequest, locals())

        return await execute_tool(
            cart_service.add_to_cart,
            request,
        )

    @server.tool(
        annotations=read_only(),
        structured_output=True,
    )
    async def view_cart() -> CartView:
        """View current cart items, total, version, ETA and checkout eligibility."""

        return await execute_tool(cart_service.view_cart)

    @server.tool(
        annotations=mutation(destructive=True),
        structured_output=True,
    )
    async def update_cart(
        operation: Literal["set_quantity", "remove", "replace", "clear"],
        dish_id: Identifier | None = None,
        replacement_dish_id: Identifier | None = None,
        quantity: Quantity | None = None,
        expected_version: Version | None = None,
        constraints: CartConstraints | None = None,
    ) -> CartView:
        """Edit the authenticated user's existing cart.

        set_quantity changes an item's absolute quantity.
        remove deletes the specified dish.
        replace atomically substitutes another eligible dish.
        clear removes every item.
        Existing restrictions remain in force.
        """

        request = validate_input(UpdateCartRequest, locals())

        return await execute_tool(
            cart_service.update_cart,
            request,
        )

    @server.tool(
        annotations=mutation(),
        structured_output=True,
    )
    async def preview_order() -> PreviewOrderResponse:
        """Preview the exact cart, delivery address, total and ETA.

        Show the preview to the user and wait for explicit confirmation.
        The returned confirmation ID expires after five minutes and
        becomes invalid if the checkout details change.
        High-value orders require independent user approval.
        """

        return await execute_tool(checkout.preview_order)

    @server.tool(
        annotations=mutation(idempotent=True),
        structured_output=True,
    )
    async def place_order(
        confirmation_id: ConfirmationID,
    ) -> OrderView:
        """Place an order using a valid preview confirmation ID.

        Call only after the user approves the current preview.
        Never fabricate a confirmation ID or bypass high-value approval.
        Retrying the same valid consumed confirmation cannot create
        a second order.
        """

        return await execute_tool(
            checkout.place_order,
            confirmation_id,
        )

    @server.tool(
        annotations=read_only(),
        structured_output=True,
    )
    async def track_order(
        order_id: UUID,
    ) -> OrderView:
        """Read the authenticated user's order status and timeline."""

        return await execute_tool(
            lifecycle.track_order,
            order_id,
        )

    @server.tool(
        annotations=mutation(destructive=True, idempotent=True),
        structured_output=True,
    )
    async def cancel_order(
        order_id: UUID,
    ) -> OrderView:
        """Cancel the user's order before preparation begins.

        Only call when the user requests cancellation.
        An already cancelled order is returned without another mutation.
        """

        return await execute_tool(
            lifecycle.cancel_order,
            order_id,
        )
