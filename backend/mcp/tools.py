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
from backend.catalogue.schemas import MenuResult, SearchFilters, SearchSort
from backend.mcp.checkout_contract import MCPPreviewResponse, describe_preview
from backend.mcp.discovery_contract import (
    DiscoveryMode,
    MCPDiscoveryResponse,
    describe_discovery,
)
from backend.mcp.execution import execute_tool
from backend.orders import checkout, lifecycle
from backend.orders.schemas import OrderView

Money = Annotated[int, Field(strict=True, gt=0, le=21_474_836)]
Quantity = Annotated[int, Field(strict=True, ge=1, le=100)]
PricePaise = Annotated[int, Field(strict=True, ge=0, le=2_147_483_601)]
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
        query: Annotated[str, Field(max_length=120)] | None = None,
        dish_query: Annotated[str, Field(max_length=120)] | None = None,
        respect_cart: bool = False,
        restaurant_id: Identifier | None = None,
        restaurant_name: Annotated[str, Field(min_length=1, max_length=160)] | None = None,
        cuisine: Annotated[str, Field(min_length=1, max_length=100)] | None = None,
        meal_type: MealType | None = None,
        diet: Diet | None = None,
        allergens: Allergens | None = None,
        budget: Money | None = None,
        max_price: Money | None = None,
        min_total_paise: PricePaise | None = None,
        max_total_paise: PricePaise | None = None,
        min_unit_paise: PricePaise | None = None,
        max_unit_paise: PricePaise | None = None,
        min_rating: Rating | None = None,
        min_dish_rating: Rating | None = None,
        max_eta_minutes: ETA | None = None,
        spice_min: Annotated[
            int,
            Field(
                strict=True,
                ge=0,
                le=5,
                description="Minimum spice 0-5. Generic spicy: 4; very spicy: 5. "
                "Use a different level only when explicitly requested.",
            ),
        ]
        | None = None,
        spice_max: Spice | None = None,
        quantity: Quantity = 1,
        limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 10,
        dishes_per_restaurant: Annotated[int, Field(strict=True, ge=1, le=25)] = 5,
        sort: SearchSort = "relevance",
        discovery_mode: DiscoveryMode = "unspecified",
    ) -> MCPDiscoveryResponse:
        """Find eligible restaurants and dishes in the user's delivery city.

        IMPORTANT: discovery_mode defaults to unspecified. Use browse only when
        the customer explicitly asks to see/browse general options; use delegated
        only when they expressly ask you to choose for them. Generic positive
        adjectives or copying saved profile constraints are NOT delegation.
        If next_action=ASK_FOOD_PREFERENCE, return exactly clarification_question
        and wait. Do not list candidate dishes, ask extra questions, or call other
        tools. Candidate records remain available for direct catalogue clients.
        PRESENT_MATCHES means use the eligible records; NO_ELIGIBLE_MATCHES means
        report unavailability without relaxing restrictions.

        If the request is vague and lacks food, cuisine, meal or preference,
        ask one focused clarification before searching. Broad discovery is
        appropriate when the customer explicitly delegates a food choice.
        Use dish_query for a named food (e.g. chicken biryani); every word must
        occur in the dish name. Query is broad catalogue search, not exact food
        matching: all words must match one field. Use cuisine, meal_type,
        restaurant_id or restaurant_name for
        those separate constraints. Do not put the full user sentence in query.
        For generic spicy food, omit query and dish_query and use spice_min=4
        (5 for very spicy); respect an explicitly requested numeric level.
        For generic dinner or dessert, use meal_type and omit text queries.
        For example: diet="veg", meal_type="dinner", allergens=["dairy"], budget=350.
        For any generic request, combine typed budget, allergens and ETA filters.
        Use the authenticated user's city; do not supply a different city.
        Start with limit=3 and dishes_per_restaurant=2 unless more are needed.
        Never suggest removing a saved allergy or dietary restriction.
        For a clear ordering request, including a delegated food choice,
        select the best eligible dish, add the requested quantity and preview.
        Ask about dish selection only when needed to resolve ambiguity.
        Never add an unapproved substitute or place an unconfirmed order.
        For additions or replacements to an existing cart, set respect_cart=true
        so discovery also applies persisted cart diet, allergies, budget and ETA.
        This does not reserve remaining cart budget: always inspect view_cart and
        validate the final combined total. A zero matching count means unavailable:
        explain or ask permission for alternatives, never silently select another
        food/city or relax a hard restriction.
        Pass constraints_to_carry from this result into add_to_cart/update_cart
        constraints (merge additional user restrictions without weakening them).
        Meal type filters dishes by their catalogue category.
        Restaurant name is an exact case-insensitive filter in the delivery city.
        Requested restaurant status distinguishes missing, closed and ineligible results.
        Nearest sorting uses geographic distance, not delivery ETA.
        Set sort=personalized ONLY when the customer explicitly requests
        recommendations based on their previous orders or personalization.
        Keep all explicit filters. Do not use this for an ordinary vague request.
        The server ranks eligible foods using this user's delivered-order history.
        Use personalization.ranked_dishes for global rank and grounded reasons.
        If status=no_history or no_matching_history, explain ordinary ranking.
        Personalized ranking never authorizes adding or ordering a dish.
        Budget is the total in INR for the requested quantity.
        Max price is the per-unit price in INR.
        Optional min/max total or unit paise express explicit price comparisons;
        set both bounds equal for exact prices. They never expand spending caps.
        Allergens are additional exclusions. Use canonical codes when possible;
        common case and spelling aliases are normalized. Never drop an unknown
        allergen or guess its meaning; ask the customer to clarify. IDs and
        confirmation tokens must be copied exactly, not normalized.
        Dietary, allergy and budget restrictions in the profile cannot
        be relaxed through these filters.
        Spice level ranges from 0 to 5.
        ETA includes preparation and estimated delivery travel.
        """

        filters = validate_input(
            SearchFilters,
            {key: value for key, value in locals().items() if key != "discovery_mode"}
            | {"allergens": allergens or []},
        )

        result = await execute_tool(
            catalogue_service.search_restaurants,
            filters,
        )
        return describe_discovery(result, filters, discovery_mode)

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
        Use filters.sort=personalized only for an explicit history-based request.
        The optional filters further restrict eligible dishes. Use dish_query for
        named food and respect_cart=true for existing cart changes.
        If is_open is false or no eligible dishes are returned, do not add items.
        Pass constraints_to_carry into cart mutations; the server independently
        validates all actual cart items and prices.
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
        Use the constraints_to_carry object returned by search_restaurants or
        get_menu plus any stricter user restrictions. Prices are computed server-side.
        Verify current cart version, combined total and restaurant before adding.
        Use update_cart to change an existing quantity.
        Never add an unrequested substitution without the user's agreement.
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
    async def preview_order() -> MCPPreviewResponse:
        """Preview the exact cart, delivery address, total and ETA.

        Show the preview to the user and wait for explicit confirmation.
        Customer interaction text is generated from the actual cart; present
        customer_interaction.text directly when possible. It does not grant
        approval. Wait for a separate explicit customer action tied to this ID.
        Obey next_action and place_order_after_chat_confirmation in the result.
        STOP_FOR_TRUSTED_HIGH_VALUE_APPROVAL means do NOT call place_order
        after chat confirmation alone. The user must complete trusted approval.
        The returned confirmation ID expires after five minutes and
        becomes invalid if the checkout details change.
        When requires_additional_approval is true (total above INR 2000),
        obtain a distinct second approval via the trusted checkout flow. An
        external MCP client cannot grant that approval using a fabricated or
        repeated tool call. If no trusted approval path is available, stop
        safely and tell the user approval is required.
        """

        preview = await execute_tool(checkout.preview_order)
        return describe_preview(preview)

    @server.tool(
        annotations=mutation(idempotent=True),
        structured_output=True,
    )
    async def place_order(
        confirmation_id: ConfirmationID,
    ) -> OrderView:
        """Place an order using a valid preview confirmation ID.

        Call only after the user approves the current preview.
        If the preview has place_order_after_chat_confirmation=false or
        STOP_FOR_TRUSTED_HIGH_VALUE_APPROVAL, do NOT call this tool until
        independent trusted high-value approval has actually succeeded.
        Chat confirmation alone, checkout_eligible, and a confirmation ID
        are not independent high-value approval. MCP cannot grant it.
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
