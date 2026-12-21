import asyncio
import re
from dataclasses import dataclass
from uuid import UUID, uuid4

from jsonschema import Draft202012Validator

from backend.cart.schemas import CartConstraints
from backend.catalogue.schemas import SearchFilters
from backend.db import get_session_factory
from backend.genie.consent import normalized_message, record_preview
from backend.genie.mcp_client import MODEL_TOOLS, ToolSpec
from backend.genie.privacy import redact_payload
from backend.genie.schemas import ConversationContext
from backend.genie.state import (
    LEASE_DURATION,
    GenieError,
    TurnLease,
    append_locked_event,
    database_now,
    fenced_turn,
    unresolved_mutations,
)
from backend.orders.schemas import PreviewOrderResponse

MUTATING_TOOLS = {
    "add_to_cart",
    "update_cart",
    "preview_order",
    "cancel_order",
    "place_order",
}

KNOWN_REJECTIONS = {
    "PROFILE_NOT_FOUND",
    "STALE_CART_VERSION",
    "CART_QUANTITY_LIMIT",
    "INVALID_QUANTITY",
    "DISH_NOT_FOUND",
    "RESTAURANT_MISMATCH",
    "CART_EMPTY",
    "ITEM_NOT_IN_CART",
    "UNSUPPORTED_ALLERGEN",
    "INVALID_BUDGET",
    "INVALID_ETA",
    "LOCATION_MISMATCH",
    "RESTAURANT_CLOSED",
    "DIET_CONFLICT",
    "ALLERGEN_CONFLICT",
    "BUDGET_EXCEEDED",
    "DELIVERY_DEADLINE_EXCEEDED",
    "CHECKOUT_BLOCKED",
    "INVALID_CONFIRMATION",
    "CONFIRMATION_EXPIRED",
    "STALE_CONFIRMATION",
    "CONFIRMATION_ALREADY_USED",
    "HIGH_VALUE_APPROVAL_REQUIRED",
    "ORDER_NOT_FOUND",
    "ORDER_CANNOT_CANCEL",
    "RESTAURANT_NOT_FOUND",
    "INVALID_ARGUMENTS",
}

DIET_ORDER = {
    "jain": 0,
    "veg": 1,
    "eggetarian": 2,
    "nonveg": 3,
}


@dataclass(frozen=True)
class ToolOutcome:
    ok: bool
    data: dict | None = None
    error_code: str | None = None
    outcome_unknown: bool = False


def validate_arguments(specification: ToolSpec, arguments: dict):
    if not isinstance(arguments, dict):
        raise GenieError(
            "INVALID_ARGUMENTS",
            "Tool arguments must be an object",
        )

    properties = specification.input_schema.get(
        "properties",
        {},
    )

    if set(arguments) - set(properties):
        raise GenieError(
            "INVALID_ARGUMENTS",
            "Undeclared tool arguments are not permitted",
        )

    errors = list(Draft202012Validator(specification.input_schema).iter_errors(arguments))

    if errors:
        raise GenieError(
            "INVALID_ARGUMENTS",
            "Arguments do not match the MCP input schema",
        )


def minimum_present(first, second):
    values = [value for value in (first, second) if value is not None]

    return min(values) if values else None


def merge_constraints(
    first: CartConstraints | None,
    second: CartConstraints | None,
) -> CartConstraints:
    first = first or CartConstraints()
    second = second or CartConstraints()

    diets = [diet for diet in (first.diet, second.diet) if diet is not None]

    return CartConstraints(
        diet=min(diets, key=DIET_ORDER.__getitem__) if diets else None,
        allergens=sorted(set(first.allergens) | set(second.allergens)),
        budget=minimum_present(first.budget, second.budget),
        max_eta_minutes=minimum_present(
            first.max_eta_minutes,
            second.max_eta_minutes,
        ),
    )


def search_constraints(arguments: dict):
    return CartConstraints(
        diet=arguments.get("diet"),
        allergens=arguments.get("allergens") or [],
        budget=arguments.get("budget"),
        max_eta_minutes=arguments.get("max_eta_minutes"),
    )


def restrict_search(arguments: dict, context: ConversationContext):
    merged = merge_constraints(
        context.constraints,
        search_constraints(arguments),
    )

    return {
        **arguments,
        **merged.model_dump(exclude_none=True),
    }


def validate_cancellation(turn, context, arguments):
    message = normalized_message(turn.user_message)

    phrases = {
        "cancel my order",
        "please cancel my order",
        "cancel the order",
        "cancel that order",
        "cancel my last order",
        "cancel it",
    }

    order_id = str(arguments.get("order_id", ""))

    known_order_requested = (
        message in phrases
        and context.last_order_id is not None
        and order_id == str(context.last_order_id)
    )

    specific_order_requested = message in {
        f"cancel order {order_id}",
        f"please cancel order {order_id}",
    }

    if not (known_order_requested or specific_order_requested):
        raise GenieError(
            "CANCELLATION_NOT_AUTHORIZED",
            "Explicit cancellation of the specified order is required",
        )


def prepare_model_call(
    lease: TurnLease,
    specification: ToolSpec,
    arguments: dict,
):
    validate_arguments(specification, arguments)

    name = specification.name

    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        if unresolved_mutations(session, turn):
            raise GenieError(
                "TURN_RECOVERY_REQUIRED",
                "An earlier commerce operation is unresolved",
            )

        context = ConversationContext.model_validate(conversation.context_state)

        effective = dict(arguments)

        if name == "search_restaurants":
            effective = restrict_search(effective, context)

            # Bound the number of recommendations supplied to the model.
            effective["limit"] = min(effective.get("limit", 10), 10)

            effective["dishes_per_restaurant"] = min(
                effective.get("dishes_per_restaurant", 5),
                5,
            )

        elif name == "get_menu":
            filters = restrict_search(
                effective.get("filters") or {},
                context,
            )

            filters["limit"] = min(filters.get("limit", 25), 25)

            effective["filters"] = filters

        elif name in {"add_to_cart", "update_cart"}:
            requested = CartConstraints.model_validate(effective.get("constraints") or {})

            constraints = merge_constraints(
                context.constraints,
                requested,
            )

            effective["constraints"] = constraints.model_dump(exclude_none=True)

            if context.cart_version is None:
                raise GenieError(
                    "CART_VERSION_REQUIRED",
                    "Read the current cart before modifying it",
                )

            requested_version = effective.get("expected_version")

            if requested_version not in {None, context.cart_version}:
                raise GenieError(
                    "STALE_CART_VERSION",
                    "Cart version must match the last observed cart",
                )

            effective["expected_version"] = context.cart_version

        elif name == "cancel_order":
            validate_cancellation(turn, context, effective)

        validate_arguments(specification, effective)

        call_id = str(uuid4())

        # Refresh the execution lease before the bounded HTTP call.
        turn.lease_expires_at = database_now(session) + LEASE_DURATION

        append_locked_event(
            session,
            turn,
            "tool_started",
            {
                "call_id": call_id,
                "name": name,
                "mutating": name in MUTATING_TOOLS,
                "arguments": effective,
            },
        )

        return call_id, effective


def cart_version_known(lease: TurnLease) -> bool:
    with get_session_factory().begin() as session:
        conversation, _ = fenced_turn(session, lease)

        return (
            ConversationContext.model_validate(conversation.context_state).cart_version is not None
        )


def model_safe_result(value):
    value = redact_payload(value)

    if isinstance(value, dict):
        return {
            key: model_safe_result(item)
            for key, item in value.items()
            if key
            not in {
                "delivery_address",
                "address_line",
                "latitude",
                "longitude",
            }
        }

    if isinstance(value, list):
        return [model_safe_result(item) for item in value]

    return value


def complete_model_call(
    lease: TurnLease,
    call_id: str,
    name: str,
    arguments: dict,
    data: dict,
):
    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        if name == "preview_order":
            preview = PreviewOrderResponse.model_validate(data)

            pending = record_preview(
                session,
                lease,
                preview,
            )

            data = {
                **pending.preview,
                "checkout_id": str(pending.checkout_id),
                "consent_status": pending.status,
            }

        elif name == "search_restaurants":
            context.last_search = SearchFilters.model_validate(arguments)

            context.constraints = merge_constraints(
                context.constraints,
                search_constraints(arguments),
            )

            context.last_candidate_ids = [
                dish["id"]
                for restaurant in data["restaurants"]
                for dish in restaurant["matching_dishes"]
            ][:100]

        elif name == "get_menu":
            context.last_restaurant_id = data["restaurant"]["id"]

            context.constraints = merge_constraints(
                context.constraints,
                search_constraints(arguments.get("filters") or {}),
            )

            context.last_candidate_ids = [dish["id"] for dish in data["dishes"]][:100]

        elif name in {
            "view_cart",
            "add_to_cart",
            "update_cart",
        }:
            context.cart_version = data["version"]

            if name != "view_cart":
                context.constraints = merge_constraints(
                    context.constraints,
                    CartConstraints.model_validate(arguments.get("constraints") or {}),
                )

        elif name in {"track_order", "cancel_order"}:
            context.last_order_id = UUID(str(data["order_id"]))

        conversation.context_state = ConversationContext.model_validate(
            context.model_dump()
        ).model_dump(mode="json")

        conversation.context_version += 1

        append_locked_event(
            session,
            turn,
            "tool_completed",
            {
                "call_id": call_id,
                "name": name,
                "result": data,
            },
        )

        return model_safe_result(data)


def fail_model_call(
    lease: TurnLease,
    call_id: str,
    name: str,
    code: str,
    *,
    outcome_unknown: bool,
):
    with get_session_factory().begin() as session:
        _, turn = fenced_turn(session, lease)

        append_locked_event(
            session,
            turn,
            "tool_failed",
            {
                "call_id": call_id,
                "name": name,
                "error_code": code,
                "outcome_unknown": outcome_unknown,
            },
        )


def rejection_code(result):
    text = " ".join(getattr(block, "text", "") for block in result.content)

    for code in KNOWN_REJECTIONS:
        if re.search(rf"\b{code}:", text):
            return code

    return "MCP_TOOL_FAILED"


class GenieToolExecutor:
    def __init__(
        self,
        lease: TurnLease,
        client,
        specifications: dict[str, ToolSpec],
    ):
        self.lease = lease
        self.client = client
        self.specifications = specifications

    def model_tools(self):
        return [
            specification
            for name, specification in self.specifications.items()
            if name in MODEL_TOOLS
        ]

    async def execute(
        self,
        name: str,
        arguments: dict,
    ) -> ToolOutcome:
        if name not in MODEL_TOOLS:
            raise GenieError(
                "TOOL_NOT_AUTHORIZED",
                "Tool is not available to the model",
            )

        specification = self.specifications.get(name)

        if specification is None:
            raise GenieError(
                "TOOL_UNAVAILABLE",
                "MCP tool is unavailable",
            )

        validate_arguments(specification, arguments)

        if name in {"add_to_cart", "update_cart"}:
            known = await asyncio.to_thread(
                cart_version_known,
                self.lease,
            )

            if not known:
                cart = await self.execute("view_cart", {})

                if not cart.ok:
                    return cart

        call_id, effective = await asyncio.to_thread(
            prepare_model_call,
            self.lease,
            specification,
            arguments,
        )

        try:
            async with asyncio.timeout(25):
                result = await self.client.call_tool(
                    name,
                    effective,
                )

        except Exception:  # noqa: BLE001 - Fail closed at the MCP transport boundary.
            unknown = name in MUTATING_TOOLS

            await asyncio.to_thread(
                fail_model_call,
                self.lease,
                call_id,
                name,
                "MCP_TRANSPORT_FAILURE",
                outcome_unknown=unknown,
            )

            return ToolOutcome(
                ok=False,
                error_code="MCP_TRANSPORT_FAILURE",
                outcome_unknown=unknown,
            )

        if result.is_error:
            code = rejection_code(result)

            unknown = name in MUTATING_TOOLS and code not in KNOWN_REJECTIONS

            await asyncio.to_thread(
                fail_model_call,
                self.lease,
                call_id,
                name,
                code,
                outcome_unknown=unknown,
            )

            return ToolOutcome(
                ok=False,
                error_code=code,
                outcome_unknown=unknown,
            )

        data = result.structured_content

        if not isinstance(data, dict):
            unknown = name in MUTATING_TOOLS

            await asyncio.to_thread(
                fail_model_call,
                self.lease,
                call_id,
                name,
                "INVALID_MCP_RESULT",
                outcome_unknown=unknown,
            )

            return ToolOutcome(
                ok=False,
                error_code="INVALID_MCP_RESULT",
                outcome_unknown=unknown,
            )

        try:
            safe_data = await asyncio.to_thread(
                complete_model_call,
                self.lease,
                call_id,
                name,
                effective,
                data,
            )

        except GenieError as exc:
            if name != "preview_order" or exc.code == "EXECUTION_LEASE_LOST":
                raise

            # An unrecorded preview cannot authorize an order.
            await asyncio.to_thread(
                fail_model_call,
                self.lease,
                call_id,
                name,
                exc.code,
                outcome_unknown=False,
            )

            return ToolOutcome(
                ok=False,
                error_code=exc.code,
            )

        return ToolOutcome(
            ok=True,
            data=safe_data,
        )
