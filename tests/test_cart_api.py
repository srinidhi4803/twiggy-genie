from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import delete, insert, select
from sqlalchemy.exc import IntegrityError

from backend.cart.schemas import AddToCartRequest
from backend.cart.service import add_to_cart
from backend.catalogue.ingestion import CatalogueSource, seed_catalogue
from backend.db import get_session_factory
from backend.main import create_app
from backend.models import CartItem, Dish, Restaurant, User, UserProfile
from backend.models.genie import GenieEvent, GenieTurn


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


def test_cart_budget_approval_lifecycle(client, cart_data):
    from cryptography.fernet import Fernet

    from backend.auth.security import authenticate_token
    from backend.cart.budget_approval import (
        CartChange,
        approve_cart_change,
        quote_cart_change,
    )
    from backend.policies.constraints import PolicyViolation

    city, ids = cart_data
    headers = signup(client, city)
    cipher = Fernet(Fernet.generate_key())

    response = add(client, headers, ids["safe"], quantity=4)
    assert response.status_code == 200
    original = response.json()
    assert original["total_paise"] == 48000

    with get_session_factory().begin() as session:
        user_id = authenticate_token(session, headers["Authorization"].split()[1], "api").user_id

        quote = quote_cart_change(
            session,
            user_id,
            CartChange(
                operation="add",
                dish_id=ids["alt"],
                quantity=1,
                expected_version=original["version"],
            ),
            cipher=cipher,
        )

    assert quote is not None
    assert quote.exact_budget == 570
    assert quote.allow_up_to_2000
    assert client.get("/api/cart", headers=headers).json() == original

    print("PASS: Budget quotation does not modify cart")

    with get_session_factory().begin() as session:
        updated = approve_cart_change(
            session,
            user_id,
            quote.approval_token,
            "up_to_2000",
            cipher=cipher,
        )

    assert updated.total_paise == 57000
    assert updated.budget_paise == 200000

    print("PASS: Approval automatically adds original dish")

    with pytest.raises(PolicyViolation), get_session_factory().begin() as session:
        approve_cart_change(
            session,
            user_id,
            quote.approval_token,
            "up_to_2000",
            cipher=cipher,
        )

    print("PASS: Approval cannot be replayed")

    with get_session_factory().begin() as session:
        quote = quote_cart_change(
            session,
            user_id,
            CartChange(
                operation="set_quantity",
                dish_id=ids["safe"],
                quantity=17,
                expected_version=updated.version,
            ),
            cipher=cipher,
        )

    assert quote is not None
    assert quote.exact_budget == 2130
    assert not quote.allow_up_to_2000

    with get_session_factory().begin() as session:
        final = approve_cart_change(
            session,
            user_id,
            quote.approval_token,
            "exact",
            cipher=cipher,
        )
        profile = session.get(UserProfile, user_id)

        assert profile.default_budget_paise == 50000

    assert final.total_paise == 213000
    assert final.requires_additional_approval

    print("PASS: Quantity increase and high-value threshold verified")
    print("PASS: Saved profile budget unchanged")


def test_recommendation_budget_workflow(client, cart_data, monkeypatch):
    city, ids = cart_data
    headers = signup(client, city)
    other_headers = signup(client, city)

    cipher = Fernet(Fernet.generate_key())
    monkeypatch.setattr(
        "backend.cart.budget_approval.approval_cipher",
        lambda: cipher,
    )

    user_id = UUID(client.get("/api/auth/me", headers=headers).json()["user_id"])

    conversation = client.post(
        "/api/genie/conversations",
        headers=headers,
    )

    assert conversation.status_code == 201

    turn_id = uuid4()
    call_id = str(uuid4())

    # Simulate persisted evidence from a successful search.
    # No model or external provider is needed.
    with get_session_factory().begin() as session:
        session.add(
            GenieTurn(
                id=turn_id,
                conversation_id=UUID(conversation.json()["id"]),
                user_id=user_id,
                client_request_id=uuid4(),
                turn_number=1,
                next_event_sequence=4,
                action="MESSAGE",
                user_message="Find food without dairy under INR 150",
                assistant_message="Here is a matching recommendation.",
                status="COMPLETED",
                finished_at=datetime.now(UTC),
            )
        )
        session.flush()

        session.add_all(
            [
                GenieEvent(
                    turn_id=turn_id,
                    sequence=1,
                    event_type="tool_started",
                    payload={
                        "name": "search_restaurants",
                        "call_id": call_id,
                        "mutating": False,
                        "arguments": {
                            "diet": "veg",
                            "allergens": ["dairy"],
                            "budget": 150,
                        },
                    },
                ),
                GenieEvent(
                    turn_id=turn_id,
                    sequence=2,
                    event_type="tool_completed",
                    payload={
                        "name": "search_restaurants",
                        "call_id": call_id,
                        "result": {"restaurants": [{"matching_dishes": [{"id": ids["safe"]}]}]},
                    },
                ),
                GenieEvent(
                    turn_id=turn_id,
                    sequence=3,
                    event_type="assistant_message",
                    payload={
                        "text": "Here is a matching recommendation.",
                        "recommendation_ids": [ids["safe"]],
                    },
                ),
            ]
        )

    endpoint = "/api/cart/change/recommendation"

    request = {
        "turn_id": str(turn_id),
        "search_call_id": call_id,
        "dish_id": ids["safe"],
        "expected_version": 0,
    }

    foreign = client.post(endpoint, headers=other_headers, json=request)

    assert foreign.status_code >= 400

    invalid = client.post(
        endpoint,
        headers=headers,
        json={**request, "dish_id": ids["alt"]},
    )

    assert invalid.status_code >= 400

    print("PASS: Foreign and unverified recommendations rejected")

    first = client.post(endpoint, headers=headers, json=request)

    assert first.status_code == 200, first.text
    assert first.json()["status"] == "updated"

    cart = first.json()["cart"]

    assert cart["total_paise"] == 12000
    print("PASS: Selected dish added without LLM")

    exceeded = client.post(
        endpoint,
        headers=headers,
        json={**request, "expected_version": cart["version"]},
    )

    assert exceeded.status_code == 200, exceeded.text
    assert exceeded.json()["status"] == "budget_required"

    quote = exceeded.json()["quote"]

    assert quote["proposed_total_paise"] == 24000
    assert client.get("/api/cart", headers=headers).json() == cart

    print("PASS: Budget conflict leaves cart unchanged")

    approved = client.post(
        "/api/cart/change/approve",
        headers=headers,
        json={
            "approval_token": quote["approval_token"],
            "choice": "up_to_2000",
        },
    )

    assert approved.status_code == 200, approved.text
    cart = approved.json()

    assert cart["total_paise"] == 24000
    assert cart["budget_paise"] == 200000

    third = client.post(
        endpoint,
        headers=headers,
        json={**request, "expected_version": cart["version"]},
    )

    assert third.status_code == 200, third.text
    assert third.json()["status"] == "updated"
    assert third.json()["cart"]["total_paise"] == 36000

    print("PASS: No repeated approval below INR 2,000")

    blocked = add(client, headers, ids["dairy"])

    assert blocked.status_code == 422
    assert blocked.json()["detail"]["code"] == "ALLERGEN_CONFLICT"

    profile = client.get("/api/auth/me", headers=headers).json()["profile"]
    assert profile["budget"] == 500

    print("PASS: Original food restrictions and profile budget preserved")
