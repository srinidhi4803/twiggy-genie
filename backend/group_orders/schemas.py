from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.auth.schemas import AllergenCode, Diet, ProfileConstraints
from backend.cart.schemas import CartConstraints, CartView
from backend.catalogue.categories import MealType
from backend.catalogue.schemas import DishView, RestaurantView

Money = Annotated[int, Field(strict=True, gt=0, le=21_474_836)]
SplitMode = Literal["by_item", "equal"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GroupParticipant(Contract):
    participant_id: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    dish_query: str | None = Field(default=None, min_length=1, max_length=120)
    meal_type: MealType | None = None
    diet: Diet | None = None
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=32)
    quantity: int = Field(default=1, strict=True, ge=1, le=100)
    budget: Money | None = None
    spice_min: int | None = Field(default=None, strict=True, ge=0, le=5)
    spice_max: int | None = Field(default=None, strict=True, ge=0, le=5)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value):
        return ProfileConstraints.normalize_allergens(value)

    @model_validator(mode="after")
    def check_spice(self) -> Self:
        if (
            self.spice_min is not None
            and self.spice_max is not None
            and self.spice_min > self.spice_max
        ):
            raise ValueError("Invalid participant spice range")
        return self


class GroupOrderRequest(Contract):
    participants: list[GroupParticipant] = Field(min_length=2, max_length=20)
    budget: Money | None = None
    diet: Diet | None = None
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=32)
    max_eta_minutes: int | None = Field(default=None, strict=True, gt=0, le=240)
    restaurant_id: str | None = Field(default=None, min_length=1, max_length=16)
    restaurant_name: str | None = Field(default=None, min_length=1, max_length=160)
    cuisine: str | None = Field(default=None, min_length=1, max_length=100)
    split_mode: SplitMode = "by_item"

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value):
        return ProfileConstraints.normalize_allergens(value)

    @model_validator(mode="after")
    def check_group(self) -> Self:
        ids = [person.participant_id.casefold() for person in self.participants]
        if len(set(ids)) != len(ids):
            raise ValueError("Participant IDs must be unique")
        if sum(person.quantity for person in self.participants) > 100:
            raise ValueError("Group cannot order more than 100 servings")
        return self


class GroupAllocation(Contract):
    participant_id: str
    dish: DishView
    share_paise: int = Field(ge=0)


class GroupPlan(Contract):
    status: Literal[
        "READY",
        "NO_FEASIBLE_PLAN",
        "BUDGET_APPROVAL_REQUIRED",
        "CART_NOT_EMPTY",
    ]
    message: str
    participant_count: int
    split_mode: SplitMode
    effective_budget_paise: int
    requested_budget_paise: int | None = None
    minimum_required_paise: int | None = None
    cart_version: int
    restaurant: RestaurantView | None = None
    allocations: list[GroupAllocation] = Field(default_factory=list)
    total_paise: int | None = None
    eta_minutes: int | None = None
    constraints_to_carry: CartConstraints | None = None
    requires_additional_approval: bool = False
    group_plan_token: str | None = None
    expires_in_seconds: int | None = None


class GroupTicket(Contract):
    kind: Literal["group-order-v1"]
    user_id: UUID
    cart_id: UUID | None
    cart_version: int
    profile_version: int
    request: GroupOrderRequest
    plan_hash: str


class GroupApplyRequest(Contract):
    group_plan_token: str = Field(min_length=1, max_length=32768)


class GroupApplyResult(Contract):
    cart: CartView
    allocations: list[GroupAllocation]
    split_mode: SplitMode
    message: str
