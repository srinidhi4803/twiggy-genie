import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from backend.auth.schemas import AllergenCode, Diet, ProfileConstraints
from backend.catalogue.categories import MealType


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str | None = Field(default=None, min_length=1, max_length=120)
    restaurant_id: str | None = Field(default=None, max_length=16)
    restaurant_name: str | None = Field(default=None, min_length=1, max_length=160)
    cuisine: str | None = Field(default=None, min_length=1, max_length=100)

    meal_type: MealType | None = None
    diet: Diet | None = None
    allergens: list[AllergenCode] = Field(default_factory=list, max_length=32)

    budget: int | None = Field(default=None, strict=True, gt=0, le=21_474_836)

    max_price: int | None = Field(default=None, strict=True, gt=0, le=21_474_836)

    min_rating: float | None = Field(default=None, ge=0, le=5)
    min_dish_rating: float | None = Field(default=None, ge=0, le=5)

    max_eta_minutes: int | None = Field(default=None, strict=True, gt=0, le=240)

    spice_min: int | None = Field(default=None, strict=True, ge=0, le=5)
    spice_max: int | None = Field(default=None, strict=True, ge=0, le=5)

    quantity: int = Field(default=1, strict=True, ge=1, le=100)
    limit: int = Field(default=10, strict=True, ge=1, le=50)
    dishes_per_restaurant: int = Field(default=5, strict=True, ge=1, le=25)

    sort: Literal["relevance", "rating", "price", "eta", "nearest"] = "relevance"

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value):
        return ProfileConstraints.normalize_allergens(value)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value):
        if value is not None and not re.search(r"\w", value):
            raise ValueError("Search query must contain searchable text")
        return value

    @model_validator(mode="after")
    def validate_ranges(self) -> Self:
        if (
            self.spice_min is not None
            and self.spice_max is not None
            and self.spice_min > self.spice_max
        ):
            raise ValueError("Invalid spice level range")

        return self


class RestaurantView(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int


class DishView(BaseModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price_paise: int
    price_rupees: float
    quantity: int
    line_total_paise: int
    prep_minutes: int
    eta_minutes: int
    rating: float


class RestaurantMatch(BaseModel):
    restaurant: RestaurantView
    distance_km: float | None = Field(default=None, ge=0)
    matching_dishes: list[DishView]
    matched_dish_count: int


class SearchResult(BaseModel):
    requested_restaurant_status: (
        Literal[
            "available",
            "not_found",
            "closed",
            "no_eligible_dishes",
        ]
        | None
    ) = None

    restaurants: list[RestaurantMatch]
    matching_restaurant_count: int
    matching_dish_count: int
    budget_paise: int


class MenuResult(BaseModel):
    restaurant: RestaurantView
    dishes: list[DishView]
    matching_dish_count: int
    budget_paise: int
