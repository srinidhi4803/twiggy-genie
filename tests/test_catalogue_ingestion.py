import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from backend.catalogue.ingestion import CatalogueSource, seed_catalogue
from backend.db import get_session_factory
from backend.models import Dish, Restaurant, dish_allergens


def sample_data():
    return {
        "restaurants": [
            {
                "id": "RTEST001",
                "name": "Test Restaurant",
                "city": "Test City",
                "cuisine": "Test Cuisine",
                "description": "Test description",
                "lat": 17.4,
                "lng": 78.4,
                "rating": 4.5,
                "open_hours": "18:00-02:00",
                "is_open": True,
                "price_band": 2,
            }
        ],
        "dishes": [
            {
                "id": "DTEST001",
                "restaurant_id": "RTEST001",
                "name": "Test Dish",
                "veg_type": "veg",
                "jain_friendly": True,
                "spice_level": 0,
                "allergens": ["dairy", "peanut"],
                "price": 199,
                "prep_minutes": 15,
                "rating": 4.2,
            }
        ],
    }


def test_valid_catalogue():
    result = CatalogueSource.model_validate(sample_data())

    assert result.dishes[0].spice_level == 0
    assert result.restaurants[0].open_hours == "18:00-02:00"


@pytest.mark.parametrize("collection", ["restaurants", "dishes"])
def test_duplicate_ids_rejected(collection):
    data = sample_data()
    data[collection].append(data[collection][0].copy())

    with pytest.raises(ValidationError):
        CatalogueSource.model_validate(data)


def test_orphaned_dish_rejected():
    data = sample_data()
    data["dishes"][0]["restaurant_id"] = "UNKNOWN"

    with pytest.raises(ValidationError):
        CatalogueSource.model_validate(data)


@pytest.mark.parametrize(
    "changes",
    [
        {"veg_type": "invalid"},
        {"veg_type": "nonveg", "jain_friendly": True},
        {"price": 0},
        {"price": -1},
        {"spice_level": 6},
        {"prep_minutes": 0},
        {"allergens": ["peanut", "peanut"]},
    ],
)
def test_invalid_dish_rejected(changes):
    data = sample_data()
    data["dishes"][0].update(changes)

    with pytest.raises(ValidationError):
        CatalogueSource.model_validate(data)


def test_idempotent_import_and_allergen_update():
    data = sample_data()
    catalogue = CatalogueSource.model_validate(data)

    with get_session_factory()() as session:
        try:
            seed_catalogue(session, catalogue)
            seed_catalogue(session, catalogue)

            assert (
                session.scalar(
                    select(func.count()).select_from(Restaurant).where(Restaurant.id == "RTEST001")
                )
                == 1
            )

            assert (
                session.scalar(select(func.count()).select_from(Dish).where(Dish.id == "DTEST001"))
                == 1
            )

            assert session.get(Dish, "DTEST001").price_paise == 19900

            data["dishes"][0]["allergens"] = ["gluten"]
            seed_catalogue(session, CatalogueSource.model_validate(data))

            codes = session.scalars(
                select(dish_allergens.c.allergen_code).where(dish_allergens.c.dish_id == "DTEST001")
            ).all()

            assert codes == ["gluten"]

        finally:
            session.rollback()


@pytest.mark.parametrize(
    "changes",
    [
        {"price_paise": 0},
        {"spice_level": 6},
        {"veg_type": "invalid"},
        {"veg_type": "nonveg", "jain_friendly": True},
        {"restaurant_id": "UNKNOWN"},
    ],
)
def test_database_rejects_invalid_updates(changes):
    catalogue = CatalogueSource.model_validate(sample_data())

    with get_session_factory()() as session:
        try:
            seed_catalogue(session, catalogue)

            with pytest.raises(IntegrityError):
                session.execute(update(Dish).where(Dish.id == "DTEST001").values(**changes))

        finally:
            session.rollback()
