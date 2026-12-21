from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from backend.auth.security import token_digest
from backend.catalogue.ingestion import CatalogueSource, seed_catalogue
from backend.db import get_session_factory
from backend.main import create_app
from backend.models import (
    CheckoutConfirmation,
    Dish,
    Order,
    Restaurant,
    User,
    UserProfile,
)
from backend.orders.checkout import order_view, place_order
from backend.orders.lifecycle import advance_due_orders


@pytest.fixture
def checkout_data():
    suffix = uuid4().hex[:8]
    city = f"Checkout Test City {suffix}"
    restaurant_id = f"R{suffix}"

    dishes = [
        {
            "id": f"D{suffix}A",
            "restaurant_id": restaurant_id,
            "name": "Test Lunch",
            "veg_type": "veg",
            "jain_friendly": True,
            "spice_level": 3,
            "allergens": [],
            "price": 125,
            "prep_minutes": 15,
            "rating": 4.5,
        },
        {
            "id": f"D{suffix}B",
            "restaurant_id": restaurant_id,
            "name": "Test Feast",
            "veg_type": "veg",
            "jain_friendly": True,
            "spice_level": 3,
            "allergens": [],
            "price": 300,
            "prep_minutes": 20,
            "rating": 4.5,
        },
    ]

    data = CatalogueSource.model_validate(
        {
            "restaurants": [
                {
                    "id": restaurant_id,
                    "name": "Checkout Test Restaurant",
                    "city": city,
                    "cuisine": "Test",
                    "description": "Test fixture",
                    "lat": 17.4,
                    "lng": 78.4,
                    "rating": 4.5,
                    "open_hours": "10:00-23:00",
                    "is_open": True,
                    "price_band": 2,
                }
            ],
            "dishes": dishes,
        }
    )

    with get_session_factory().begin() as session:
        seed_catalogue(session, data)

    try:
        yield city, restaurant_id, dishes[0]["id"], dishes[1]["id"]
    finally:
        with get_session_factory().begin() as session:
            users = select(UserProfile.user_id).where(UserProfile.city == city)

            session.execute(delete(Order).where(Order.user_id.in_(users)))

            session.execute(delete(User).where(User.id.in_(users)))

            session.execute(delete(Dish).where(Dish.restaurant_id == restaurant_id))

            session.execute(delete(Restaurant).where(Restaurant.id == restaurant_id))


@pytest.fixture
def client():
    with TestClient(create_app()) as test_client:
        yield test_client


def profile_data(city, budget=500):
    return {
        "diet": "veg",
        "allergens": [],
        "city": city,
        "budget": budget,
        "address_line": "Test address",
        "latitude": 17.4,
        "longitude": 78.4,
    }


def signup(client, city, budget=500):
    result = client.post(
        "/api/auth/signup",
        json={
            "email": f"checkout-{uuid4().hex}@example.com",
            "password": "CheckoutTestPassword-123",
            "profile": profile_data(city, budget),
        },
    )

    assert result.status_code == 201

    headers = {"Authorization": f"Bearer {result.json()['token']}"}

    user_id = UUID(client.get("/api/auth/me", headers=headers).json()["user_id"])

    return headers, user_id


def prepare(client, headers, dish_id, quantity=1):
    added = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_id, "quantity": quantity},
    )

    assert added.status_code == 200

    preview = client.post(
        "/api/orders/preview",
        headers=headers,
    )

    assert preview.status_code == 200

    return preview.json()


def place(client, headers, confirmation_id):
    return client.post(
        "/api/orders/place",
        headers=headers,
        json={"confirmation_id": confirmation_id},
    )


def count_orders(user_id):
    with get_session_factory()() as session:
        return session.scalar(
            select(func.count()).select_from(Order).where(Order.user_id == user_id)
        )


def test_missing_and_forged_confirmation(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_id},
    )

    assert client.post("/api/orders/place", headers=headers, json={}).status_code == 422

    forged = place(client, headers, "x" * 43)

    assert forged.json()["detail"]["code"] == "INVALID_CONFIRMATION"
    assert count_orders(user_id) == 0


def test_successful_checkout_replay_and_snapshot(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)
    confirmation_id = preview["confirmation_id"]

    first = place(client, headers, confirmation_id)

    assert first.status_code == 200

    order = first.json()

    assert order["status"] == "PLACED"
    assert order["total_paise"] == 12500

    second = place(client, headers, confirmation_id)

    assert second.status_code == 200
    assert second.json()["replayed"]
    assert second.json()["order_id"] == order["order_id"]
    assert count_orders(user_id) == 1

    assert client.get("/api/cart", headers=headers).json()["items"] == []

    with get_session_factory().begin() as session:
        session.execute(update(Dish).where(Dish.id == dish_id).values(price_paise=15000))

        stored = session.get(Order, UUID(order["order_id"]))
        snapshot = order_view(session, stored)

        assert snapshot.items[0].unit_price_paise == 12500
        assert snapshot.total_paise == 12500


def test_confirmation_cannot_cross_users(client, checkout_data):
    city, _, dish_id, _ = checkout_data

    first, user_a = signup(client, city)
    second, user_b = signup(client, city)

    preview = prepare(client, first, dish_id)
    prepare(client, second, dish_id)

    response = place(client, second, preview["confirmation_id"])

    assert response.json()["detail"]["code"] == "INVALID_CONFIRMATION"
    assert count_orders(user_a) == 0
    assert count_orders(user_b) == 0


def test_cart_edit_invalidates_confirmation(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)

    changed = client.patch(
        "/api/cart",
        headers=headers,
        json={
            "operation": "set_quantity",
            "dish_id": dish_id,
            "quantity": 2,
        },
    )

    assert changed.status_code == 200

    response = place(client, headers, preview["confirmation_id"])

    assert response.json()["detail"]["code"] == "STALE_CONFIRMATION"
    assert count_orders(user_id) == 0


def test_profile_edit_invalidates_confirmation(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)

    profile = profile_data(city)
    profile["diet"] = "jain"

    assert client.put("/api/auth/profile", headers=headers, json=profile).status_code == 200

    response = place(client, headers, preview["confirmation_id"])

    assert response.json()["detail"]["code"] == "STALE_CONFIRMATION"
    assert count_orders(user_id) == 0


def test_price_change_invalidates_confirmation(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)

    with get_session_factory().begin() as session:
        session.execute(update(Dish).where(Dish.id == dish_id).values(price_paise=13000))

    response = place(client, headers, preview["confirmation_id"])

    assert response.json()["detail"]["code"] == "STALE_CONFIRMATION"
    assert count_orders(user_id) == 0


def test_closed_restaurant_blocks_checkout(client, checkout_data):
    city, restaurant_id, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)

    with get_session_factory().begin() as session:
        session.execute(
            update(Restaurant).where(Restaurant.id == restaurant_id).values(is_open=False)
        )

    response = place(client, headers, preview["confirmation_id"])

    assert response.json()["detail"]["code"] == "RESTAURANT_CLOSED"
    assert count_orders(user_id) == 0


def test_expired_confirmation(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)
    confirmation_id = preview["confirmation_id"]

    with get_session_factory().begin() as session:
        record = session.get(CheckoutConfirmation, token_digest(confirmation_id))

        now = datetime.now(UTC)
        record.created_at = now - timedelta(minutes=10)
        record.expires_at = now - timedelta(minutes=5)

    response = place(client, headers, confirmation_id)

    assert response.json()["detail"]["code"] == "CONFIRMATION_EXPIRED"
    assert count_orders(user_id) == 0


def test_high_value_requires_independent_approval(client, checkout_data):
    city, _, _, dish_id = checkout_data
    headers, user_id = signup(client, city, budget=3000)

    preview = prepare(client, headers, dish_id, quantity=8)

    confirmation_id = preview["confirmation_id"]

    assert preview["cart"]["total_paise"] == 240000
    assert preview["requires_additional_approval"]

    blocked = place(client, headers, confirmation_id)

    assert blocked.json()["detail"]["code"] == "HIGH_VALUE_APPROVAL_REQUIRED"
    assert count_orders(user_id) == 0

    with get_session_factory()() as session:
        try:
            with pytest.raises(IntegrityError):
                session.execute(
                    update(CheckoutConfirmation)
                    .where(CheckoutConfirmation.token_digest == token_digest(confirmation_id))
                    .values(consumed_at=datetime.now(UTC))
                )
        finally:
            session.rollback()

    mcp = client.post("/api/auth/mcp-token", headers=headers)

    assert mcp.status_code == 200

    mcp_headers = {"Authorization": f"Bearer {mcp.json()['token']}"}

    unauthorized = client.post(
        "/api/orders/approve-high-value",
        headers=mcp_headers,
        json={"confirmation_id": confirmation_id},
    )

    assert unauthorized.status_code == 401

    approved = client.post(
        "/api/orders/approve-high-value",
        headers=headers,
        json={"confirmation_id": confirmation_id},
    )

    assert approved.status_code == 200
    assert approved.json()["approved"]

    result = place(client, headers, confirmation_id)

    assert result.status_code == 200
    assert count_orders(user_id) == 1


def test_concurrent_checkout_creates_one_order(client, checkout_data):
    city, _, dish_id, _ = checkout_data
    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)

    confirmation_id = preview["confirmation_id"]
    barrier = Barrier(2)

    def worker():
        with get_session_factory().begin() as session:
            barrier.wait(timeout=10)

            return place_order(session, user_id, confirmation_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: worker(), range(2)))

    assert results[0].order_id == results[1].order_id
    assert sorted(result.replayed for result in results) == [False, True]

    assert count_orders(user_id) == 1


def create_test_order(client, checkout_data):
    city, _, dish_id, _ = checkout_data

    headers, user_id = signup(client, city)

    preview = prepare(client, headers, dish_id)
    response = place(client, headers, preview["confirmation_id"])

    assert response.status_code == 200

    return headers, user_id, response.json()


def test_order_tracking_ownership(client, checkout_data):
    headers, _, order = create_test_order(client, checkout_data)

    other_headers, _ = signup(client, checkout_data[0])

    path = f"/api/orders/{order['order_id']}"

    assert client.get(path).status_code == 401

    own = client.get(path, headers=headers)

    assert own.status_code == 200
    assert own.json()["order_id"] == order["order_id"]
    assert own.json()["total_paise"] == 12500

    foreign = client.get(path, headers=other_headers)

    assert foreign.status_code == 404
    assert foreign.json()["detail"]["code"] == "ORDER_NOT_FOUND"

    foreign_cancel = client.post(
        f"{path}/cancel",
        headers=other_headers,
    )

    assert foreign_cancel.status_code == 404
    assert foreign_cancel.json()["detail"]["code"] == "ORDER_NOT_FOUND"


def test_order_lifecycle_recovers_after_downtime(client, checkout_data):
    headers, _, order = create_test_order(client, checkout_data)

    order_id = UUID(order["order_id"])

    with get_session_factory().begin() as session:
        stored = session.get(Order, order_id)
        first_transition = stored.next_transition_at

        advance_due_orders(
            session,
            now=first_transition + timedelta(seconds=1),
        )

    path = f"/api/orders/{order_id}"

    accepted = client.get(path, headers=headers)

    assert accepted.status_code == 200
    assert accepted.json()["status"] == "ACCEPTED"

    # A new transaction simulates a restarted worker.
    with get_session_factory().begin() as session:
        advance_due_orders(
            session,
            now=first_transition + timedelta(seconds=120),
        )

    finished = client.get(path, headers=headers)

    assert finished.status_code == 200

    result = finished.json()

    assert result["status"] == "DELIVERED"

    assert [event["status"] for event in result["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]

    times = [datetime.fromisoformat(event["occurred_at"]) for event in result["timeline"]]

    assert times == sorted(times)
    assert len(set(times)) == 5

    with get_session_factory()() as session:
        stored = session.get(Order, order_id)

        assert stored.next_transition_at is None


def test_order_cancellation_is_idempotent(client, checkout_data):
    headers, _, order = create_test_order(client, checkout_data)

    order_id = UUID(order["order_id"])

    # Keep the order in its cancellation window deterministically.
    with get_session_factory().begin() as session:
        stored = session.get(Order, order_id)
        stored.next_transition_at = datetime.now(UTC) + timedelta(minutes=5)

    path = f"/api/orders/{order_id}/cancel"

    assert client.post(path).status_code == 401

    cancelled = client.post(path, headers=headers)

    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"

    again = client.post(path, headers=headers)

    assert again.status_code == 200
    assert again.json()["status"] == "CANCELLED"

    with get_session_factory().begin() as session:
        advance_due_orders(
            session,
            now=datetime.now(UTC) + timedelta(minutes=10),
        )

        stored = session.get(Order, order_id)

        assert stored.status == "CANCELLED"
        assert stored.next_transition_at is None

        result = order_view(session, stored)

        assert [event.status for event in result.timeline] == [
            "PLACED",
            "CANCELLED",
        ]


def test_cancellation_after_preparation_is_rejected(client, checkout_data):
    headers, _, order = create_test_order(client, checkout_data)

    order_id = UUID(order["order_id"])

    with get_session_factory().begin() as session:
        stored = session.get(Order, order_id)

        advance_due_orders(
            session,
            now=stored.next_transition_at + timedelta(seconds=6),
        )

    response = client.post(
        f"/api/orders/{order_id}/cancel",
        headers=headers,
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "ORDER_CANNOT_CANCEL"

    tracked = client.get(
        f"/api/orders/{order_id}",
        headers=headers,
    )

    assert tracked.json()["status"] in {
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    }

    assert "CANCELLED" not in [event["status"] for event in tracked.json()["timeline"]]


def test_concurrent_lifecycle_workers(client, checkout_data):
    _, _, order = create_test_order(client, checkout_data)

    order_id = UUID(order["order_id"])

    with get_session_factory()() as session:
        stored = session.get(Order, order_id)

        future = stored.created_at + timedelta(minutes=5)

    barrier = Barrier(2)

    def worker():
        with get_session_factory().begin() as session:
            barrier.wait(timeout=10)

            return advance_due_orders(session, now=future)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda _: worker(), range(2)))

    with get_session_factory()() as session:
        stored = session.get(Order, order_id)

        assert stored.status == "DELIVERED"
        assert stored.next_transition_at is None

        result = order_view(session, stored)

        assert [event.status for event in result.timeline] == [
            "PLACED",
            "ACCEPTED",
            "PREPARING",
            "OUT_FOR_DELIVERY",
            "DELIVERED",
        ]
