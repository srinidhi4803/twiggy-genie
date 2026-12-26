from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import ValidationError

from backend.cart.schemas import CartConstraints, CartView
from backend.catalogue.schemas import MenuResult, SearchFilters, SearchResult
from backend.genie.executor import merge_constraints
from backend.genie.intents import (
    CartAddAction,
    CartAdjustQuantityAction,
    CartRemoveAction,
    CartReplaceAction,
    CartSetQuantityAction,
    DiscoveryAction,
    IntentConstraints,
    MenuAction,
)
from backend.genie.price_constraints import PRICE_FIELDS, format_price_bounds
from backend.genie.plan_state import (
    EntityOption,
    IntentExecution,
    PendingInteraction,
    StepReceipt,
)
from backend.genie.recommendations import (
    alternative_search,
    rank_recommendations,
    recommendation_pool,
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
    "discovery.menu": "get_menu",
    "discovery.search": "search_restaurants",
    "discovery.recommend": "search_restaurants",
    "discovery.guided": "search_restaurants",
    "cart.view": "view_cart",
    "cart.add": "add_to_cart",
    "cart.set_quantity": "update_cart",
    "cart.adjust_quantity": "update_cart",
    "cart.remove": "update_cart",
    "cart.clear": "update_cart",
    "cart.replace": "update_cart",
    "checkout.preview": "preview_order",
    "orders.track": "track_order",
    "orders.cancel": "cancel_order",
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


def combine_price_bounds(requirements):
    return {
        field: (maximum if field.startswith("min_") else minimum)(
            getattr(item, field) for item in requirements
        )
        for field in PRICE_FIELDS
    }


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
    replacement_quantities = [
        item.action.quantity
        for item in execution.plan.steps
        if isinstance(item.action, CartReplaceAction)
        and item.action.replacement.source == "step_result"
        and item.action.replacement.from_step == step.id
        and item.action.quantity is not None
    ]

    quantity = max(
        [
            action.quantity,
            *[addition.quantity for addition in additions],
            *replacement_quantities,
        ]
    )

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
        meal_type=action.meal_type,
        restaurant_id=restaurant_id,
        restaurant_name=restaurant_name,
        **common.model_dump(),
        max_price=minimum(item.max_price for item in requirements),
        **combine_price_bounds(requirements),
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
    recommendation_policy: bool = False,
) -> StepReceipt:
    entities = []
    cart_version = None

    if prepared.tool == "search_restaurants" and recommendation_policy and requires_selection:
        result = SearchResult.model_validate(data)
        entities = rank_recommendations(
            result,
            prepared.arguments.get("sort", "relevance"),
        )

    elif prepared.tool == "search_restaurants":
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
                    restaurant_id=match.restaurant.id,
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

    elif prepared.tool == "get_menu":
        menu = MenuResult.model_validate(data)

        entities.append(
            EntityOption(
                entity="restaurant",
                resource_id=menu.restaurant.id,
                label=menu.restaurant.name,
            )
        )

        entities.extend(
            EntityOption(
                entity="dish",
                resource_id=dish.id,
                restaurant_id=menu.restaurant.id,
                label=(
                    f"{dish.name[:75]} - "
                    f"INR {dish.line_total_paise / 100:.2f} - "
                    f"Spice level {dish.spice_level}/5 - "
                    f"{dish.eta_minutes} min"
                )[:200],
            )
            for dish in menu.dishes
        )

    elif prepared.tool in {"view_cart", "add_to_cart", "update_cart"}:
        cart = CartView.model_validate(data)
        cart_version = cart.version
        items = cart.items

        if prepared.tool == "add_to_cart":
            items = [item for item in items if item.dish_id == prepared.arguments["dish_id"]]

        if prepared.tool == "update_cart":
            operation = prepared.arguments["operation"]

            if operation in {"clear", "remove"}:
                items = []
            else:
                affected_id = (
                    prepared.arguments["replacement_dish_id"]
                    if operation == "replace"
                    else prepared.arguments["dish_id"]
                )

                items = [item for item in items if item.dish_id == affected_id]

        entities.extend(
            EntityOption(
                entity="dish",
                resource_id=item.dish_id,
                label=item.name,
            )
            for item in items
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
        recommendation_policy=False,
        budget_quote_probe=None,
    ):
        self.executor = executor
        self.recommendation_policy = recommendation_policy
        self.budget_quote_probe = budget_quote_probe
        self.budget_quote = None

        # Trusted caller decision, not an LLM-generated permission.
        self.allow_delegated_selection = allow_delegated_selection

    def needs_recommendations(self, execution):
        if not self.recommendation_policy:
            return False

        step = execution.current_step

        if not isinstance(step.action, DiscoveryAction):
            return False

        return (
            step.action.kind == "discovery.guided"
            or execution.cursor == len(execution.plan.steps) - 1
            or (
                execution.require_explicit_selection
                and bool(dependent_additions(execution, step.id))
            )
        )

    def validate_support(self, execution):
        for step in execution.plan.steps[execution.cursor :]:
            action = step.action

            if action.kind in {"orders.track", "orders.cancel"}:
                if action.target.source != "id":
                    return "ORDER_REFERENCE_REQUIRED"

                try:
                    UUID(action.target.value)
                except (TypeError, ValueError, AttributeError):
                    return "ORDER_REFERENCE_REQUIRED"

            if action.kind not in SUPPORTED_ACTIONS:
                return "UNSUPPORTED_PLAN_ACTION"

            if (
                isinstance(action, DiscoveryAction)
                and action.restaurant is not None
                and action.restaurant.source not in {"id", "name"}
            ):
                return "RESTAURANT_RESOLUTION_REQUIRED"

            if isinstance(action, MenuAction) and action.restaurant.source != "id":
                return "RESTAURANT_RESOLUTION_REQUIRED"

            if isinstance(action, CartAddAction) and action.target.source != "step_result":
                return "DISH_RESOLUTION_REQUIRED"

            if isinstance(
                action,
                (
                    CartRemoveAction,
                    CartSetQuantityAction,
                    CartAdjustQuantityAction,
                    CartReplaceAction,
                ),
            ) and action.target.source not in {"id", "name", "context", "step_result"}:
                return "CART_REFERENCE_REQUIRED"

            if isinstance(action, CartReplaceAction):
                if action.replacement.source != "step_result":
                    return "REPLACEMENT_DISCOVERY_REQUIRED"

                source = next(
                    item for item in execution.plan.steps if item.id == action.replacement.from_step
                )

                if not isinstance(source.action, (DiscoveryAction, MenuAction)):
                    return "REPLACEMENT_DISCOVERY_REQUIRED"

        return None

    async def prepare(self, execution):
        step = execution.current_step
        action = step.action

        if isinstance(action, DiscoveryAction):
            try:
                filters = compile_discovery(execution)
            except (ValidationError, ValueError):
                return RejectedStep("INVALID_SEARCH_CONSTRAINTS")

            arguments = filters.model_dump(exclude_none=True)

            if self.needs_recommendations(execution):
                arguments = recommendation_pool(arguments)

            return PreparedCall(
                step.id,
                "search_restaurants",
                arguments,
            )

        if isinstance(action, MenuAction):
            requirements = [execution.plan.constraints]

            if action.constraints is not None:
                requirements.append(action.constraints)

            quantities = [
                item.action.quantity or 1
                for item in execution.plan.steps
                if isinstance(item.action, CartReplaceAction)
                and item.action.replacement.from_step == step.id
            ]

            common = combine_cart_constraints(requirements)

            try:
                filters = SearchFilters(
                    **common.model_dump(),
                    max_price=minimum(item.max_price for item in requirements),
                    **combine_price_bounds(requirements),
                    spice_min=maximum(item.spice_min for item in requirements),
                    spice_max=minimum(item.spice_max for item in requirements),
                    min_rating=maximum(item.min_rating for item in requirements),
                    quantity=max([1, *quantities]),
                    sort="rating",
                    limit=25,
                )
            except ValidationError:
                return RejectedStep("INVALID_SEARCH_CONSTRAINTS")

            return PreparedCall(
                step.id,
                "get_menu",
                {
                    "restaurant_id": action.restaurant.value,
                    "filters": filters.model_dump(exclude_none=True),
                },
            )

        if isinstance(action, CartAddAction):
            return await self.prepare_addition(execution)

        if action.kind == "cart.view":
            return PreparedCall(step.id, "view_cart", {})

        if SUPPORTED_ACTIONS.get(action.kind) == "update_cart":
            return await self.prepare_cart_edit(execution)

        if action.kind in {"orders.track", "orders.cancel"}:
            return PreparedCall(
                step.id,
                SUPPORTED_ACTIONS[action.kind],
                {"order_id": action.target.value},
            )

        if action.kind == "checkout.preview":
            return PreparedCall(step.id, "preview_order", {})

        return RejectedStep("UNSUPPORTED_PLAN_ACTION")

    async def resolve_discovery_result(self, prepared, outcome, execution=None):
        """Offer alternatives using the same hard constraints."""

        result = SearchResult.model_validate(outcome.data)

        if self.recommendation_policy:
            if (
                not result.matching_dish_count
                and self.budget_quote_probe is not None
                and execution is not None
                and result.requested_restaurant_status not in {"not_found", "closed"}
            ):
                self.budget_quote = await self.budget_quote_probe(execution)

                if self.budget_quote is not None:
                    return outcome, ("Matching food is available but exceeds your current budget.")

            comparison = {
                field: prepared.arguments[field]
                for field in PRICE_FIELDS if prepared.arguments.get(field) is not None
            }
            if not result.matching_dish_count and any(
                field.startswith("min_") for field in comparison
            ):
                return outcome, (
                    f"I couldn't find a dish priced {format_price_bounds(comparison)} "
                    "that also meets your active budget and other restrictions."
                )

            arguments, notice = alternative_search(prepared.arguments, result)

            if arguments is None:
                return outcome, notice

            alternative = await self.executor.execute(
                "search_restaurants",
                arguments,
            )

            if not alternative.ok:
                return outcome, notice + " I could not retrieve alternatives."

            matches = SearchResult.model_validate(alternative.data)

            if not matches.restaurants:
                return alternative, notice + " No eligible alternatives were found."

            return alternative, notice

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

        maximum_options = 2 if self.recommendation_policy else 3

        options = [entity for entity in receipt.entities if entity.entity == "dish"][
            :maximum_options
        ]

        remaining = execution.plan.steps[execution.cursor + 1 :]
        following = remaining[0].action if remaining else None

        resumes_addition = (
            isinstance(following, CartAddAction)
            and following.target.source == "step_result"
            and following.target.from_step == receipt.step_id
        )

        if not self.recommendation_policy and not options and (not remaining or resumes_addition):
            return None

        result = await self.executor.execute("view_cart", {})

        if not result.ok:
            return RejectedStep(result.error_code or "CART_READ_FAILED")

        cart = CartView.model_validate(result.data)

        if not options:
            return PendingInteraction(
                kind="clarification",
                resume_plan=False,
                question=(
                    receipt.notice + " What would you prefer instead?"
                    if self.recommendation_policy and receipt.notice
                    else "No eligible dishes were found. What else would you like?"
                ),
                cart_version=cart.version,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )

        question = "Which of these eligible dishes would you like?"

        if receipt.notice:
            question = receipt.notice + " Which alternative would you like?"

        elif self.recommendation_policy:
            if execution.current_step.action.kind == "discovery.guided":
                question = (
                    "Here are some highly rated nearby options. "
                    "What kind of food are you in the mood for?"
                )

            elif not remaining:
                constraints = execution.current_step.action.constraints
                if execution.plan.constraints.ranking == "personalized" or (
                    constraints is not None and constraints.ranking == "personalized"
                ):
                    question = (
                        "Here are eligible recommendations, ranked by your history when available."
                    )
                else:
                    question = "Here are the best matching nearby options."

        return PendingInteraction(
            kind="choice",
            resume_plan=resumes_addition,
            question=question,
            options=options,
            cart_version=cart.version,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    async def revalidate_selected_dish(
        self,
        selected,
        requirements,
        quantity,
    ):
        if selected.restaurant_id is None:
            return RejectedStep("SELECTION_NO_LONGER_ELIGIBLE")

        constraints = combine_cart_constraints(requirements)

        try:
            filters = SearchFilters(
                **constraints.model_dump(),
                max_price=minimum(item.max_price for item in requirements),
                **combine_price_bounds(requirements),
                spice_min=maximum(item.spice_min for item in requirements),
                spice_max=minimum(item.spice_max for item in requirements),
                min_rating=maximum(item.min_rating for item in requirements),
                quantity=quantity,
                limit=25,
            )
        except ValidationError:
            return RejectedStep("INVALID_SEARCH_CONSTRAINTS")

        result = await self.executor.execute(
            "get_menu",
            {
                "restaurant_id": selected.restaurant_id,
                "filters": filters.model_dump(exclude_none=True),
            },
        )

        if not result.ok:
            return RejectedStep(result.error_code or "MENU_READ_FAILED")

        menu = MenuResult.model_validate(result.data)

        if menu.restaurant.id != selected.restaurant_id or not any(
            dish.id == selected.resource_id and dish.restaurant_id == selected.restaurant_id
            for dish in menu.dishes
        ):
            return RejectedStep("SELECTION_NO_LONGER_ELIGIBLE")

        return None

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
            and not execution.require_explicit_selection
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

        if execution.selected_option is not None:
            expiry = execution.selected_expires_at

            if expiry is None or datetime.now(UTC) >= expiry:
                return RejectedStep("SELECTION_EXPIRED")

            rejection = await self.revalidate_selected_dish(
                selected,
                requirements,
                action.quantity,
            )

            if rejection is not None:
                return rejection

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

    def resolve_cart_target(self, execution, cart, reference, *, allow_selection=True):
        candidates = list(cart.items)

        if reference.source == "id":
            candidates = [item for item in candidates if item.dish_id == reference.value]

        elif reference.source == "name":
            name = " ".join(reference.value.casefold().split())

            candidates = [
                item for item in candidates if " ".join(item.name.casefold().split()) == name
            ]

        elif reference.source == "step_result":
            receipt = next(
                (item for item in execution.receipts if item.step_id == reference.from_step),
                None,
            )

            if receipt is None:
                return RejectedStep("MISSING_CART_REFERENCE")

            identifiers = {
                entity.resource_id for entity in receipt.entities if entity.entity == "dish"
            }

            candidates = [item for item in candidates if item.dish_id in identifiers]

        if not candidates:
            return RejectedStep("ITEM_NOT_IN_CART")

        selected = execution.selected_option if allow_selection else None

        if selected is not None:
            if execution.selected_cart_version != cart.version:
                return RejectedStep("STALE_CART_VERSION")

            for item in candidates:
                if selected.entity == "dish" and selected.resource_id == item.dish_id:
                    return item

            return RejectedStep("INVALID_SELECTION")

        if len(candidates) == 1 and reference.ordinal is None:
            return candidates[0]

        if not allow_selection or len(candidates) > 10:
            return PendingInteraction(
                kind="clarification",
                resume_plan=False,
                question="Which exact item in your cart should I change?",
                cart_version=cart.version,
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )

        return PendingInteraction(
            kind="choice",
            question="Which item in your cart should I change?",
            options=[
                EntityOption(
                    entity="dish",
                    resource_id=item.dish_id,
                    label=item.name,
                )
                for item in candidates
            ],
            cart_version=cart.version,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    def resolve_replacement(self, execution, cart, target, action):
        receipt = next(
            (item for item in execution.receipts if item.step_id == action.replacement.from_step),
            None,
        )

        if receipt is None:
            return RejectedStep("MISSING_SEARCH_RESULT")

        candidates = [
            entity
            for entity in receipt.entities
            if entity.entity == "dish" and entity.resource_id != target.dish_id
        ]

        if not candidates:
            return RejectedStep("NO_ELIGIBLE_REPLACEMENT")

        selected = execution.selected_option

        if selected is not None:
            if execution.selected_cart_version != cart.version:
                return RejectedStep("STALE_CART_VERSION")

            if selected not in candidates:
                return RejectedStep("INVALID_SELECTION")

            return selected

        source = next(
            item.action for item in execution.plan.steps if item.id == action.replacement.from_step
        )

        if (
            not receipt.requires_selection
            and not execution.require_explicit_selection
            and action.replacement.ordinal is None
            and (
                len(candidates) == 1
                or (
                    self.allow_delegated_selection
                    and isinstance(source, DiscoveryAction)
                    and source.selection_hint == "choose_best"
                )
            )
        ):
            return candidates[0]

        return PendingInteraction(
            kind="choice",
            question=f"Which eligible dish should replace {target.name}?",
            options=candidates[:3],
            cart_version=cart.version,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    async def prepare_cart_edit(self, execution):
        step = execution.current_step
        action = step.action

        observed = await self.executor.execute("view_cart", {})

        if not observed.ok:
            return RejectedStep(observed.error_code or "CART_READ_FAILED")

        cart = CartView.model_validate(observed.data)

        if execution.required_cart_version is not None:
            expected_version = next(
                (
                    receipt.cart_version
                    for receipt in reversed(execution.receipts)
                    if receipt.cart_version is not None
                ),
                execution.required_cart_version,
            )

            if cart.version != expected_version:
                return RejectedStep("STALE_CART_VERSION")

        if not cart.items:
            return RejectedStep("CART_EMPTY")

        requirements = [execution.plan.constraints]

        arguments = {
            "expected_version": cart.version,
        }

        if action.kind == "cart.clear":
            arguments["operation"] = "clear"

        else:
            target = self.resolve_cart_target(
                execution,
                cart,
                action.target,
                allow_selection=not isinstance(action, CartReplaceAction),
            )

            if isinstance(target, (PendingInteraction, RejectedStep)):
                return target

            arguments["dish_id"] = target.dish_id

            if isinstance(action, CartRemoveAction):
                arguments["operation"] = "remove"

            elif isinstance(action, (CartSetQuantityAction, CartAdjustQuantityAction)):
                if isinstance(action, CartSetQuantityAction):
                    quantity = action.quantity
                else:
                    quantity = target.quantity + action.delta

                if quantity < 0 or quantity > 100:
                    return RejectedStep("INVALID_QUANTITY")

                if quantity == 0:
                    arguments["operation"] = "remove"

                else:
                    arguments.update(
                        operation="set_quantity",
                        quantity=quantity,
                    )

                    constraints = execution.plan.constraints

                    if quantity > target.quantity:
                        if (
                            constraints.max_price is not None
                            and target.unit_price_paise > constraints.max_price * 100
                        ):
                            return RejectedStep("ITEM_PRICE_EXCEEDS_LIMIT")

                        if any(
                            value is not None
                            for value in (
                                constraints.spice_min,
                                constraints.spice_max,
                                constraints.min_rating,
                            )
                        ):
                            return RejectedStep("CART_FILTER_REQUIRES_DISCOVERY")

            elif isinstance(action, CartReplaceAction):
                replacement = self.resolve_replacement(execution, cart, target, action)

                if isinstance(replacement, (PendingInteraction, RejectedStep)):
                    return replacement

                arguments.update(
                    operation="replace",
                    replacement_dish_id=replacement.resource_id,
                    quantity=action.quantity or target.quantity,
                )

                source = next(
                    item.action
                    for item in execution.plan.steps
                    if item.id == action.replacement.from_step
                )

                if (
                    isinstance(source, (DiscoveryAction, MenuAction))
                    and source.constraints is not None
                ):
                    requirements.append(source.constraints)

                if isinstance(source, MenuAction):
                    if replacement.restaurant_id != target.restaurant_id:
                        return RejectedStep("SELECTION_NO_LONGER_ELIGIBLE")

                    expiry = execution.selected_expires_at

                    if expiry is None or datetime.now(UTC) >= expiry:
                        return RejectedStep("SELECTION_EXPIRED")

                    rejection = await self.revalidate_selected_dish(
                        replacement,
                        requirements,
                        action.quantity or target.quantity,
                    )

                    if rejection is not None:
                        return rejection

            else:
                return RejectedStep("UNSUPPORTED_PLAN_ACTION")

        arguments["constraints"] = combine_cart_constraints(requirements).model_dump(
            exclude_none=True
        )

        return PreparedCall(
            step.id,
            "update_cart",
            arguments,
        )
