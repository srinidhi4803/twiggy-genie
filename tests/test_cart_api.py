from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError

from backend.cart.schemas import AddToCartRequest
from backend.cart.service import add_to_cart
from backend.catalogue.ingestion import CatalogueSource, seed_catalogue
from backend.db import get_session_factory
from backend.main import create_app
from backend.models import CartItem, Dish, Restaurant, User, UserProfile


@pytest.fixture
def cart_data():
    suffix = uuid4().hex[:8]
    city = f"Cart Test City {suffix}"

    restaurants = []
    dishes = []
    ids = {}

    for key in ("A", "B", "C"):
        restaurants.append(
            {
                "id": f"R{suffix}{key}",
                "name": f"Cart Restaurant {key}",
                "city": city,
                "cuisine": "Test",
                "description": "Test description",
                "lat": 17.4,
                "lng": 78.4,
                "rating": 4.5,
                "open_hours": "10:00-23:00",
                "is_open": key != "C",
                "price_band": 2,
            }
        )

    def add_dish(key, restaurant="A", **changes):
        ids[key] = f"D{suffix}{key}"

        record = {
            "id": ids[key],
            "restaurant_id": f"R{suffix}{restaurant}",
            "name": f"Test dish {key}",
            "veg_type": "veg",
            "jain_friendly": True,
            "spice_level": 3,
            "allergens": [],
            "price": 120,
            "prep_minutes": 15,
            "rating": 4.5,
        }

        record.update(changes)
        dishes.append(record)

    add_dish("safe")
    add_dish("alt", price=90)
    add_dish("nut", allergens=["peanut"])
    add_dish("dairy", allergens=["dairy"], jain_friendly=False)
    add_dish("meat", veg_type="nonveg", jain_friendly=False)
    add_dish("other", "B")
    add_dish("closed", "C")

    with get_session_factory().begin() as session:
        seed_catalogue(
            session,
            CatalogueSource.model_validate({"restaurants": restaurants, "dishes": dishes}),
        )

    try:
        yield city, ids
    finally:
        restaurant_ids = [row["id"] for row in restaurants]

        with get_session_factory().begin() as session:
            session.execute(
                delete(User).where(
                    User.id.in_(select(UserProfile.user_id).where(UserProfile.city == city))
                )
            )

            session.execute(delete(Dish).where(Dish.restaurant_id.in_(restaurant_ids)))

            session.execute(delete(Restaurant).where(Restaurant.id.in_(restaurant_ids)))


@pytest.fixture
def client():
    with TestClient(create_app()) as test_client:
        yield test_client


def signup(client, city):
    response = client.post(
        "/api/auth/signup",
        json={
            "email": f"cart-{uuid4().hex}@example.com",
            "password": "CartTestPassword-123",
            "profile": {
                "diet": "veg",
                "allergens": ["peanut"],
                "city": city,
                "budget": 500,
                "address_line": "Test address",
                "latitude": 17.4,
                "longitude": 78.4,
            },
        },
    )

    assert response.status_code == 201

    return {"Authorization": f"Bearer {response.json()['token']}"}


def add(client, headers, dish_id, **kwargs):
    return client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_id, **kwargs},
    )


def test_cart_budget_and_stale_version(client, cart_data):
    city, ids = cart_data
    headers = signup(client, city)

    first = add(
        client,
        headers,
        ids["safe"],
        quantity=2,
        expected_version=0,
        constraints={"budget": 300},
    )

    assert first.status_code == 200
    cart = first.json()

    assert cart["total_paise"] == 24000
    assert cart["version"] == 1

    blocked = add(client, headers, ids["alt"])

    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "BUDGET_EXCEEDED"

    unchanged = client.get("/api/cart", headers=headers).json()
    assert unchanged == cart

    updated = client.patch(
        "/api/cart",
        headers=headers,
        json={
            "operation": "set_quantity",
            "dish_id": ids["safe"],
            "quantity": 1,
            "expected_version": 1,
        },
    )

    assert updated.status_code == 200
    assert updated.json()["version"] == 2

    stale = add(client, headers, ids["alt"], expected_version=1)

    assert stale.json()["detail"]["code"] == "STALE_CART_VERSION"


@pytest.mark.parametrize(
    "dish_key, code",
    [
        ("nut", "ALLERGEN_CONFLICT"),
        ("meat", "DIET_CONFLICT"),
        ("closed", "RESTAURANT_CLOSED"),
    ],
)
def test_direct_unsafe_cart_additions_blocked(client, cart_data, dish_key, code):
    city, ids = cart_data
    headers = signup(client, city)

    response = add(client, headers, ids[dish_key])

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == code

    assert client.get("/api/cart", headers=headers).json()["items"] == []


def test_persistent_cart_restrictions(client, cart_data):
    city, ids = cart_data
    headers = signup(client, city)

    response = add(
        client,
        headers,
        ids["safe"],
        constraints={
            "diet": "jain",
            "allergens": ["dairy"],
            "budget": 300,
        },
    )

    assert response.status_code == 200

    response = add(
        client,
        headers,
        ids["dairy"],
        constraints={"diet": "nonveg", "allergens": []},
    )

    assert response.status_code == 422

    cart = client.get("/api/cart", headers=headers).json()
    assert cart["total_paise"] == 12000


def test_atomic_replacement(client, cart_data):
    city, ids = cart_data
    headers = signup(client, city)

    first = add(client, headers, ids["safe"])
    assert first.status_code == 200

    invalid = client.patch(
        "/api/cart",
        headers=headers,
        json={
            "operation": "replace",
            "dish_id": ids["safe"],
            "replacement_dish_id": ids["nut"],
        },
    )

    assert invalid.status_code == 422

    assert client.get("/api/cart", headers=headers).json() == first.json()

    other_restaurant = add(client, headers, ids["other"])

    assert other_restaurant.json()["detail"]["code"] == "RESTAURANT_MISMATCH"

    replacement = client.patch(
        "/api/cart",
        headers=headers,
        json={
            "operation": "replace",
            "dish_id": ids["safe"],
            "replacement_dish_id": ids["other"],
        },
    )

    assert replacement.status_code == 200
    assert replacement.json()["items"][0]["dish_id"] == ids["other"]


def test_cart_user_isolation(client, cart_data):
    city, ids = cart_data

    first = signup(client, city)
    second = signup(client, city)

    assert add(client, first, ids["safe"]).status_code == 200

    assert client.get("/api/cart", headers=second).json()["items"] == []

    attempt = client.patch(
        "/api/cart",
        headers=second,
        json={"operation": "remove", "dish_id": ids["safe"]},
    )

    assert attempt.json()["detail"]["code"] == "CART_EMPTY"

    assert len(client.get("/api/cart", headers=first).json()["items"]) == 1


def test_concurrent_additions_are_not_lost(client, cart_data):
    city, ids = cart_data
    headers = signup(client, city)

    user_id = UUID(client.get("/api/auth/me", headers=headers).json()["user_id"])

    barrier = Barrier(2)

    def worker():
        with get_session_factory().begin() as session:
            barrier.wait(timeout=10)

            result = add_to_cart(
                session,
                user_id,
                AddToCartRequest(dish_id=ids["safe"], quantity=1),
            )

            return result.version

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(worker) for _ in range(2)]
        versions = sorted(future.result(timeout=20) for future in futures)

    assert versions == [1, 2]

    cart = client.get("/api/cart", headers=headers).json()

    assert cart["items"][0]["quantity"] == 2
    assert cart["total_paise"] == 24000


def test_database_blocks_cross_restaurant_items(client, cart_data):
    city, ids = cart_data
    headers = signup(client, city)

    response = add(client, headers, ids["safe"])

    assert response.status_code == 200
    cart = response.json()

    with get_session_factory()() as session:
        try:
            with pytest.raises(IntegrityError):
                session.execute(
                    insert(CartItem.__table__).values(
                        cart_id=UUID(cart["cart_id"]),
                        dish_id=ids["other"],
                        restaurant_id=cart["restaurant"]["id"],
                        quantity=1,
                    )
                )
        finally:
            session.rollback()


def test_cart_requires_authentication(client):
    assert client.get("/api/cart").status_code == 401
