from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.auth.schemas import AllergenCode, Diet, ProfileConstraints
from backend.catalogue.schemas import RestaurantView


class CartConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diet: Diet | None = None
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=32)
    budget: int | None = Field(default=None, strict=True, gt=0, le=21_474_836)
    max_eta_minutes: int | None = Field(default=None, strict=True, gt=0, le=240)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value):
        return ProfileConstraints.normalize_allergens(value)


class AddToCartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dish_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(default=1, strict=True, ge=1, le=100)
    expected_version: int | None = Field(default=None, ge=0)
    constraints: CartConstraints | None = None


class UpdateCartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: Literal["set_quantity", "remove", "replace", "clear"]
    dish_id: str | None = Field(default=None, min_length=1, max_length=16)
    replacement_dish_id: str | None = Field(default=None, min_length=1, max_length=16)
    quantity: int | None = Field(default=None, strict=True, ge=1, le=100)
    expected_version: int | None = Field(default=None, ge=0)
    constraints: CartConstraints | None = None

    @model_validator(mode="after")
    def validate_operation(self) -> Self:
        if self.operation != "clear" and self.dish_id is None:
            raise ValueError("dish_id is required")

        if self.operation == "set_quantity" and self.quantity is None:
            raise ValueError("quantity is required")

        if self.operation == "replace":
            if self.replacement_dish_id is None:
                raise ValueError("replacement_dish_id is required")

            if self.replacement_dish_id == self.dish_id:
                raise ValueError("Replacement must be a different dish")

        return self


class CartIssue(BaseModel):
    code: str
    message: str
    dish_id: str | None = None


class CartLine(BaseModel):
    dish_id: str
    name: str
    restaurant_id: str
    quantity: int
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    unit_price_paise: int
    line_total_paise: int


class CartView(BaseModel):
    cart_id: UUID | None
    version: int
    restaurant: RestaurantView | None
    items: list[CartLine]
    total_paise: int
    total_rupees: float
    eta_minutes: int | None
    budget_paise: int
    checkout_eligible: bool
    requires_additional_approval: bool
    issues: list[CartIssue]
