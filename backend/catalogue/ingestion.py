import argparse
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)
from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.db import get_session_factory
from backend.models import Allergen, Dish, Restaurant, dish_allergens

Identifier = Annotated[str, Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9_-]+$")]

AllergenCode = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")]


class SourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class RestaurantSource(SourceModel):
    id: Identifier
    name: str = Field(min_length=1, max_length=200)
    city: str = Field(min_length=1, max_length=100)
    cuisine: str = Field(min_length=1, max_length=100)
    description: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    rating: float = Field(ge=0, le=5)
    open_hours: str = Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$")
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class DishSource(SourceModel):
    id: Identifier
    restaurant_id: Identifier
    name: str = Field(min_length=1, max_length=200)
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[AllergenCode]
    price: int = Field(gt=0, le=21_474_836)
    prep_minutes: int = Field(gt=0)
    rating: float = Field(ge=0, le=5)

    @field_validator("allergens")
    @classmethod
    def unique_allergens(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Duplicate allergen codes")
        return value

    @model_validator(mode="after")
    def validate_diet(self) -> Self:
        if self.jain_friendly and self.veg_type != "veg":
            raise ValueError("Jain-compatible dish must be vegetarian")
        return self


class CatalogueSource(SourceModel):
    restaurants: list[RestaurantSource]
    dishes: list[DishSource]

    @model_validator(mode="after")
    def validate_relationships(self) -> Self:
        restaurant_ids = {r.id for r in self.restaurants}
        dish_ids = {d.id for d in self.dishes}

        if not self.restaurants or not self.dishes:
            raise ValueError("Catalogue cannot be empty")

        if len(restaurant_ids) != len(self.restaurants):
            raise ValueError("Duplicate restaurant IDs")

        if len(dish_ids) != len(self.dishes):
            raise ValueError("Duplicate dish IDs")

        if any(d.restaurant_id not in restaurant_ids for d in self.dishes):
            raise ValueError("Dish references an unknown restaurant")

        return self


def load_catalogue(source: Path) -> CatalogueSource:
    restaurants = TypeAdapter(list[RestaurantSource]).validate_json(
        (source / "restaurants.json").read_bytes()
    )

    dishes = TypeAdapter(list[DishSource]).validate_json((source / "dishes.json").read_bytes())

    return CatalogueSource(restaurants=restaurants, dishes=dishes)


def upsert_rows(session: Session, table, rows, primary_key: str):
    if not rows:
        return

    statement = insert(table)

    updates = {
        column.name: statement.excluded[column.name]
        for column in table.columns
        if column.name != primary_key
    }

    if updates:
        statement = statement.on_conflict_do_update(
            index_elements=[primary_key],
            set_=updates,
        )
    else:
        statement = statement.on_conflict_do_nothing(index_elements=[primary_key])

    session.execute(statement, rows)


def seed_catalogue(session: Session, catalogue: CatalogueSource):
    # Serialize concurrent catalogue imports.
    session.execute(text("SELECT pg_advisory_xact_lock(4102026)"))

    restaurant_rows = [
        {
            "id": r.id,
            "name": r.name,
            "city": r.city,
            "cuisine": r.cuisine,
            "description_untrusted": r.description,
            "latitude": r.lat,
            "longitude": r.lng,
            "rating": r.rating,
            "open_hours": r.open_hours,
            "is_open": r.is_open,
            "price_band": r.price_band,
        }
        for r in catalogue.restaurants
    ]

    dish_rows = [
        {
            "id": d.id,
            "restaurant_id": d.restaurant_id,
            "name": d.name,
            "veg_type": d.veg_type,
            "jain_friendly": d.jain_friendly,
            "spice_level": d.spice_level,
            "price_paise": d.price * 100,
            "prep_minutes": d.prep_minutes,
            "rating": d.rating,
        }
        for d in catalogue.dishes
    ]

    allergen_codes = sorted({code for dish in catalogue.dishes for code in dish.allergens})

    links = [
        {"dish_id": dish.id, "allergen_code": code}
        for dish in catalogue.dishes
        for code in dish.allergens
    ]

    upsert_rows(session, Restaurant.__table__, restaurant_rows, "id")
    upsert_rows(
        session,
        Allergen.__table__,
        [{"code": code} for code in allergen_codes],
        "code",
    )
    upsert_rows(session, Dish.__table__, dish_rows, "id")

    # Replace relationships for supplied dishes atomically.
    session.execute(
        delete(dish_allergens).where(dish_allergens.c.dish_id.in_([d.id for d in catalogue.dishes]))
    )

    if links:
        session.execute(dish_allergens.insert(), links)

    return {
        "restaurants": len(restaurant_rows),
        "dishes": len(dish_rows),
        "allergens": len(allergen_codes),
        "allergen_links": len(links),
    }


def main():
    parser = argparse.ArgumentParser(description="Seed the Twiggy catalogue")
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()

    catalogue = load_catalogue(args.source)

    with get_session_factory().begin() as session:
        result = seed_catalogue(session, catalogue)

    print("Catalogue ingestion successful:", result)


if __name__ == "__main__":
    main()
