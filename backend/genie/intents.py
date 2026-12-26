from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.cart.schemas import CartConstraints
from backend.catalogue.categories import MealType

StepId = Annotated[
    str,
    Field(pattern=r"^[a-z][a-z0-9_]{0,31}$"),
]

Quantity = Annotated[
    int,
    Field(strict=True, ge=1, le=100),
]

Money = Annotated[
    int,
    Field(strict=True, gt=0, le=21_474_836),
]


class Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )


class IntentConstraints(CartConstraints):
    """User requirements, not proof of authorization."""

    max_price: Money | None = None
    min_total_paise: int | None = Field(default=None, strict=True, ge=0, le=2_147_483_601)
    max_total_paise: int | None = Field(default=None, strict=True, ge=0, le=2_147_483_601)
    min_unit_paise: int | None = Field(default=None, strict=True, ge=0, le=2_147_483_601)
    max_unit_paise: int | None = Field(default=None, strict=True, ge=0, le=2_147_483_601)

    spice_min: int | None = Field(default=None, strict=True, ge=0, le=5)
    spice_max: int | None = Field(default=None, strict=True, ge=0, le=5)
    min_rating: float | None = Field(default=None, ge=0, le=5)
    ranking: Literal["relevance", "nearest", "rating", "price", "eta", "personalized"] = "relevance"

    @model_validator(mode="after")
    def validate_spice_range(self) -> Self:
        if (
            self.spice_min is not None
            and self.spice_max is not None
            and self.spice_min > self.spice_max
        ):
            raise ValueError("Invalid spice range")

        return self


class EntityReference(Contract):
    """An unresolved reference, never trusted resource ownership."""

    entity: Literal["dish", "restaurant", "order"]

    source: Literal[
        "name",
        "id",
        "context",
        "offered_option",
        "step_result",
    ]

    value: str | None = Field(default=None, min_length=1, max_length=160)
    ordinal: int | None = Field(default=None, strict=True, ge=1, le=100)
    from_step: StepId | None = None

    @model_validator(mode="after")
    def validate_reference(self) -> Self:
        if self.source in {"name", "id"}:
            valid = self.value is not None and self.ordinal is None and self.from_step is None
        elif self.source == "context":
            valid = self.value is None and self.ordinal is None and self.from_step is None
        elif self.source == "offered_option":
            valid = self.ordinal is not None and self.value is None and self.from_step is None
        else:
            valid = self.from_step is not None and self.value is None

        if not valid:
            raise ValueError("Invalid reference fields")

        return self


class DishReference(EntityReference):
    entity: Literal["dish"] = "dish"


class RestaurantReference(EntityReference):
    entity: Literal["restaurant"] = "restaurant"


class OrderReference(EntityReference):
    entity: Literal["order"] = "order"


class DiscoveryAction(Contract):
    kind: Literal[
        "discovery.search",
        "discovery.recommend",
        "discovery.guided",
    ]

    query: str | None = Field(default=None, min_length=1, max_length=120)
    cuisine: str | None = Field(default=None, min_length=1, max_length=100)
    meal_type: MealType | None = None
    restaurant: RestaurantReference | None = None
    quantity: Quantity = 1

    constraints: IntentConstraints | None = None

    selection_hint: Literal["ask_user", "choose_best", "user_specified"] = "ask_user"


class MenuAction(Contract):
    kind: Literal["discovery.menu"]
    restaurant: RestaurantReference
    constraints: IntentConstraints | None = None


class CompareAction(Contract):
    kind: Literal["discovery.compare"]
    targets: list[DishReference] = Field(min_length=2, max_length=5)


class CartAddAction(Contract):
    kind: Literal["cart.add"]
    target: DishReference
    quantity: Quantity = 1
    constraints: IntentConstraints | None = None


class CartRemoveAction(Contract):
    kind: Literal["cart.remove"]
    target: DishReference


class CartSetQuantityAction(Contract):
    kind: Literal["cart.set_quantity"]
    target: DishReference
    quantity: Quantity


class CartAdjustQuantityAction(Contract):
    kind: Literal["cart.adjust_quantity"]
    target: DishReference
    delta: int = Field(strict=True, ge=-100, le=100)

    @model_validator(mode="after")
    def validate_delta(self) -> Self:
        if self.delta == 0:
            raise ValueError("Quantity adjustment cannot be zero")

        return self


class CartReplaceAction(Contract):
    kind: Literal["cart.replace"]
    target: DishReference
    replacement: DishReference
    quantity: Quantity | None = None

    @model_validator(mode="after")
    def validate_replacement(self) -> Self:
        if self.target == self.replacement:
            raise ValueError("Replacement must differ from target")

        return self


class OrderAction(Contract):
    kind: Literal[
        "orders.track",
        "orders.cancel",
        "orders.reorder",
    ]
    target: OrderReference


class BudgetChangeAction(Contract):
    kind: Literal["preferences.request_budget_change"]
    proposed_budget: Money

    # A proposed one-time budget change is not an approved override.
    scope: Literal["request", "profile"] = "request"


class ProfileChangeAction(Contract):
    kind: Literal["preferences.request_profile_change"]

    # Preserve the request for the trusted profile-update workflow.
    description: str = Field(min_length=1, max_length=500)


class SelectionAction(Contract):
    kind: Literal["conversation.select"]

    target: Annotated[
        DishReference | RestaurantReference | OrderReference,
        Field(discriminator="entity"),
    ]


class ClarificationAction(Contract):
    kind: Literal["conversation.clarify"]
    reason: Literal[
        "food_choice",
        "cuisine",
        "quantity",
        "budget",
        "delivery_time",
        "diet",
        "allergen_conflict",
        "restaurant",
        "ambiguous_reference",
        "unrepresentable_condition",
        "unspecified",
    ] = "unspecified"
    question: str = Field(min_length=1, max_length=500)


class SimpleAction(Contract):
    kind: Literal[
        "cart.view",
        "cart.clear",
        "checkout.preview",
        "orders.history",
        "preferences.view",
        "conversation.help",
        "conversation.out_of_scope",
    ]


IntentAction = Annotated[
    DiscoveryAction
    | MenuAction
    | CompareAction
    | CartAddAction
    | CartRemoveAction
    | CartSetQuantityAction
    | CartAdjustQuantityAction
    | CartReplaceAction
    | OrderAction
    | BudgetChangeAction
    | ProfileChangeAction
    | SelectionAction
    | ClarificationAction
    | SimpleAction,
    Field(discriminator="kind"),
]


class IntentStep(Contract):
    id: StepId
    depends_on: list[StepId] = Field(default_factory=list, max_length=12)
    action: IntentAction

    def references(self) -> list[EntityReference]:
        references = []

        for _, value in self.action:
            if isinstance(value, EntityReference):
                references.append(value)
            elif isinstance(value, list):
                references.extend(item for item in value if isinstance(item, EntityReference))

        return references

    @property
    def domain(self) -> str:
        return self.action.kind.split(".", 1)[0]

    @property
    def produced_entities(self) -> set[str]:
        if self.domain == "discovery":
            return {"dish", "restaurant"}

        if self.action.kind in {
            "cart.view",
            "cart.add",
            "cart.set_quantity",
            "cart.adjust_quantity",
            "cart.replace",
        }:
            return {"dish"}

        if self.action.kind in {
            "orders.history",
            "orders.track",
        }:
            return {"order"}

        if isinstance(self.action, SelectionAction):
            return {self.action.target.entity}

        return set()


class IntentPlan(Contract):
    """An ordered plan of proposed actions, not execution authority."""

    constraints: IntentConstraints = Field(default_factory=IntentConstraints)

    steps: list[IntentStep] = Field(min_length=1, max_length=12)

    @property
    def is_composite(self) -> bool:
        return len(self.steps) > 1

    @property
    def domains(self) -> list[str]:
        return list(dict.fromkeys(step.domain for step in self.steps))

    @model_validator(mode="after")
    def validate_dependencies(self) -> Self:
        previous: dict[str, IntentStep] = {}

        terminal_actions = {
            "checkout.preview",
            "conversation.clarify",
            "conversation.out_of_scope",
            "preferences.request_budget_change",
            "preferences.request_profile_change",
        }

        for index, step in enumerate(self.steps):
            if step.id in previous:
                raise ValueError("Duplicate step identifier")

            dependencies = set(step.depends_on)

            if len(dependencies) != len(step.depends_on):
                raise ValueError("Duplicate dependency")

            if not dependencies.issubset(previous):
                raise ValueError("Dependencies must refer to earlier steps")

            for reference in step.references():
                if reference.source != "step_result":
                    continue

                source = reference.from_step

                if source not in dependencies:
                    raise ValueError("Result reference requires an explicit dependency")

                if reference.entity not in previous[source].produced_entities:
                    raise ValueError("Dependency cannot produce the referenced entity")

            if step.action.kind in terminal_actions and index != len(self.steps) - 1:
                raise ValueError("Decision boundary must end the current plan")

            previous[step.id] = step

        return self
