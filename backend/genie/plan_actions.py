from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError

from backend.cart.schemas import CartConstraints, CartView
from backend.catalogue.schemas import SearchFilters, SearchResult
from backend.genie.executor import merge_constraints
from backend.genie.intents import (
    CartAddAction,
    DiscoveryAction,
    IntentConstraints,
)
from backend.genie.plan_state import (
    EntityOption,
    IntentExecution,
    PendingInteraction,
    StepReceipt,
)


@dataclass(frozen=True)
class PreparedCall:
    step_id: str
    tool: str
    arguments: dict


@dataclass(frozen=True)
class RejectedStep:
    code: str


SUPPORTED_ACTIONS = {
    "discovery.search": "search_restaurants",
    "discovery.recommend": "search_restaurants",
    "discovery.guided": "search_restaurants",
    "cart.view": "view_cart",
    "cart.add": "add_to_cart",
    "checkout.preview": "preview_order",
}


def minimum(values):
    present = [value for value in values if value is not None]
    return min(present) if present else None


def maximum(values):
    present = [value for value in values if value is not None]
    return max(present) if present else None


def combine_cart_constraints(
    requirements: list[IntentConstraints],
) -> CartConstraints:
    result = CartConstraints()

    for requirement in requirements:
        result = merge_constraints(result, requirement)

    return result


def dependent_additions(execution, step_id):
    return [
        step.action
        for step in execution.plan.steps
        if isinstance(step.action, CartAddAction)
        and step.action.target.source == "step_result"
        and step.action.target.from_step == step_id
    ]


def compile_discovery(execution: IntentExecution) -> SearchFilters:
    step = execution.current_step
    action = step.action

    if not isinstance(action, DiscoveryAction):
        raise TypeError("Expected discovery action")

    additions = dependent_additions(execution, step.id)

    requirements = [
        execution.plan.constraints,
        *([action.constraints] if action.constraints else []),
        *[addition.constraints for addition in additions if addition.constraints is not None],
    ]

    common = combine_cart_constraints(requirements)

    # Search for the quantity needed by downstream actions.
    quantity = max([action.quantity, *[addition.quantity for addition in additions]])

    ranking = next(
        (item.ranking for item in reversed(requirements) if item.ranking != "relevance"),
        "nearest" if action.kind == "discovery.guided" else "relevance",
    )

    restaurant_id = None
    restaurant_name = None

    if action.restaurant is not None:
        if action.restaurant.source == "id":
            restaurant_id = action.restaurant.value
        elif action.restaurant.source == "name":
            restaurant_name = action.restaurant.value
        else:
            raise ValueError("Restaurant reference must be resolved first")

    return SearchFilters(
        query=action.query,
        cuisine=action.cuisine,
        restaurant_id=restaurant_id,
        restaurant_name=restaurant_name,
        **common.model_dump(),
        max_price=minimum(item.max_price for item in requirements),
        spice_min=maximum(item.spice_min for item in requirements),
        spice_max=minimum(item.spice_max for item in requirements),
        min_rating=maximum(item.min_rating for item in requirements),
        quantity=quantity,
        sort=ranking,
        limit=3,
        dishes_per_restaurant=1 if action.kind == "discovery.guided" else 3,
    )


def receipt_for_call(
    prepared: PreparedCall,
    data: dict,
    *,
    notice: str | None = None,
    requires_selection: bool = False,
) -> StepReceipt:
    entities = []
    cart_version = None

    if prepared.tool == "search_restaurants":
        result = SearchResult.model_validate(data)

        for match in result.restaurants:
            entities.append(
                EntityOption(
                    entity="restaurant",
                    resource_id=match.restaurant.id,
                    label=match.restaurant.name,
                )
            )

            entities.extend(
                EntityOption(
                    entity="dish",
                    resource_id=dish.id,
                    label=(
                        f"{dish.name[:75]} - {match.restaurant.name[:60]}"
                        f" - INR {dish.line_total_paise / 100:.2f}"
                        f" - {dish.eta_minutes} min"
                        + (
                            f" - {match.distance_km:.1f} km"
                            if match.distance_km is not None
                            else ""
                        )
                    )[:200],
                )
                for dish in match.matching_dishes
            )

    elif prepared.tool in {"view_cart", "add_to_cart"}:
        cart = CartView.model_validate(data)
        cart_version = cart.version

        entities.extend(
            EntityOption(
                entity="dish",
                resource_id=item.dish_id,
                label=item.name,
            )
            for item in cart.items
        )

    elif prepared.tool == "preview_order":
        cart_version = CartView.model_validate(data["cart"]).version

    return StepReceipt(
        step_id=prepared.step_id,
        notice=notice,
        requires_selection=requires_selection,
        entities=entities,
        cart_version=cart_version,
    )


class CommercePlanDriver:
    def __init__(
        self,
        executor,
        *,
        allow_delegated_selection=False,
    ):
        self.executor = executor

        # Trusted caller decision, not an LLM-generated permission.
        self.allow_delegated_selection = allow_delegated_selection

    def validate_support(self, execution):
        for step in execution.plan.steps[execution.cursor :]:
            action = step.action

            if action.kind not in SUPPORTED_ACTIONS:
                return "UNSUPPORTED_PLAN_ACTION"

            if (
                isinstance(action, DiscoveryAction)
                and action.restaurant is not None
                and action.restaurant.source not in {"id", "name"}
            ):
                return "RESTAURANT_RESOLUTION_REQUIRED"

            if isinstance(action, CartAddAction) and action.target.source != "step_result":
                return "DISH_RESOLUTION_REQUIRED"

        return None

    async def prepare(self, execution):
        step = execution.current_step
        action = step.action

        if isinstance(action, DiscoveryAction):
            try:
                filters = compile_discovery(execution)
            except (ValidationError, ValueError):
                return RejectedStep("INVALID_SEARCH_CONSTRAINTS")

            return PreparedCall(
                step.id,
                "search_restaurants",
                filters.model_dump(exclude_none=True),
            )

        if isinstance(action, CartAddAction):
            return await self.prepare_addition(execution)

        if action.kind == "cart.view":
            return PreparedCall(step.id, "view_cart", {})

        if action.kind == "checkout.preview":
            return PreparedCall(step.id, "preview_order", {})

        return RejectedStep("UNSUPPORTED_PLAN_ACTION")

    async def resolve_discovery_result(self, prepared, outcome):
        """Offer alternatives using the same hard constraints."""

        result = SearchResult.model_validate(outcome.data)

        notices = {
            "not_found": ("That restaurant is not available in your delivery city."),
            "closed": "That restaurant is currently closed.",
            "no_eligible_dishes": ("That restaurant has no dishes matching your requirements."),
        }

        notice = notices.get(result.requested_restaurant_status)

        if notice is None:
            return outcome, None

        arguments = dict(prepared.arguments)

        requested_name = arguments.pop("restaurant_name", None)
        arguments.pop("restaurant_id", None)

        # Only remove a duplicate restaurant-name query.
        # Preserve actual food, cuisine and dietary requirements.
        query = arguments.get("query")

        if requested_name and query and query.casefold() == requested_name.casefold():
            arguments.pop("query")

        arguments["limit"] = 3
        arguments["dishes_per_restaurant"] = 1

        if arguments.get("sort") == "relevance":
            arguments["sort"] = "nearest"

        alternative = await self.executor.execute("search_restaurants", arguments)

        if not alternative.ok:
            return outcome, notice + " I could not retrieve alternatives."

        alternatives = SearchResult.model_validate(alternative.data)

        if not alternatives.restaurants:
            return alternative, notice + " No eligible alternatives were found."

        return alternative, notice

    async def discovery_interaction(self, execution, receipt):
        if not receipt.requires_selection:
            return None

        options = [entity for entity in receipt.entities if entity.entity == "dish"][:3]

        remaining = execution.plan.steps[execution.cursor + 1 :]
        following = remaining[0].action if remaining else None

        resumes_addition = (
            isinstance(following, CartAddAction)
            and following.target.source == "step_result"
            and following.target.from_step == receipt.step_id
        )

        if not options and (not remaining or resumes_addition):
            return None

        result = await self.executor.execute("view_cart", {})

        if not result.ok:
            return RejectedStep(result.error_code or "CART_READ_FAILED")

        cart = CartView.model_validate(result.data)

        if not options:
            return PendingInteraction(
                kind="clarification",
                resume_plan=False,
                question="No eligible dishes were found. What else would you like?",
                cart_version=cart.version,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )

        question = "Which of these eligible dishes would you like?"

        if receipt.notice:
            question = receipt.notice + " Which alternative would you like?"

        return PendingInteraction(
            kind="choice",
            resume_plan=resumes_addition,
            question=question,
            options=options,
            cart_version=cart.version,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    async def prepare_addition(self, execution):
        step = execution.current_step
        action = step.action

        source_id = action.target.from_step

        source_step = next(
            (item for item in execution.plan.steps if item.id == source_id),
            None,
        )

        receipt = next(
            (item for item in execution.receipts if item.step_id == source_id),
            None,
        )

        if receipt is None or source_step is None:
            return RejectedStep("MISSING_SEARCH_RESULT")

        candidates = [entity for entity in receipt.entities if entity.entity == "dish"]

        if not candidates:
            return RejectedStep("NO_ELIGIBLE_DISH")

        cart_result = await self.executor.execute("view_cart", {})

        if not cart_result.ok:
            return RejectedStep(cart_result.error_code or "CART_READ_FAILED")

        cart = CartView.model_validate(cart_result.data)

        selected = execution.selected_option

        if selected is not None:
            if execution.selected_cart_version != cart.version:
                return RejectedStep("STALE_CART_VERSION")

            if selected not in candidates:
                return RejectedStep("INVALID_SELECTION")

        elif (
            not receipt.requires_selection
            and action.target.ordinal is None
            and (
                len(candidates) == 1
                or (
                    isinstance(source_step.action, DiscoveryAction)
                    and source_step.action.selection_hint == "choose_best"
                    and self.allow_delegated_selection
                )
            )
        ):
            selected = candidates[0]

        else:
            return PendingInteraction(
                kind="choice",
                question="Which of these eligible dishes would you like?",
                options=candidates[:3],
                cart_version=cart.version,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )

        requirements = [execution.plan.constraints]

        if (
            isinstance(source_step.action, DiscoveryAction)
            and source_step.action.constraints is not None
        ):
            requirements.append(source_step.action.constraints)

        if action.constraints is not None:
            requirements.append(action.constraints)

        constraints = combine_cart_constraints(requirements)

        return PreparedCall(
            step.id,
            "add_to_cart",
            {
                "dish_id": selected.resource_id,
                "quantity": action.quantity,
                "expected_version": cart.version,
                "constraints": constraints.model_dump(exclude_none=True),
            },
        )
