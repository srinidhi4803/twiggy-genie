from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.auth.security import authenticate_token
from backend.db import get_session_factory
from backend.main import create_app
from backend.models import Restaurant, User, UserProfile


@pytest.fixture
def auth_city():
    suffix = uuid4().hex[:10]
    city = f"Auth Test City {suffix}"
    restaurant_id = f"R{suffix}"

    with get_session_factory().begin() as session:
        session.add(
            Restaurant(
                id=restaurant_id,
                name="Authentication Test Restaurant",
                city=city,
                cuisine="Test",
                description_untrusted="Test fixture",
                latitude=17.4,
                longitude=78.4,
                rating=4.5,
                open_hours="10:00-23:00",
                is_open=True,
                price_band=2,
            )
        )

    try:
        yield city
    finally:
        with get_session_factory().begin() as session:
            session.execute(
                delete(User).where(
                    User.id.in_(select(UserProfile.user_id).where(UserProfile.city == city))
                )
            )
            session.execute(delete(Restaurant).where(Restaurant.id == restaurant_id))


@pytest.fixture
def client():
    with TestClient(create_app()) as test_client:
        yield test_client


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def profile_data(city):
    return {
        "diet": "veg",
        "allergens": ["peanuts"],
        "city": city,
        "budget": 500,
        "address_line": "Test delivery address",
        "latitude": 17.4,
        "longitude": 78.4,
    }


def signup_data(city):
    return {
        "email": f"auth-{uuid4().hex}@example.com",
        "password": "TestPassword-OnlyForTests-123",
        "profile": profile_data(city),
    }


def test_eval_contract_and_user_isolation(client, auth_city):
    payload = {
        "diet": "jain",
        "allergens": ["gluten"],
        "city": auth_city,
        "budget": 300,
    }

    first = client.post("/api/eval/token", json=payload)
    second = client.post("/api/eval/token", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert set(first.json()) == {"token"}
    assert first.headers["cache-control"] == "no-store"

    token_a = first.json()["token"]
    token_b = second.json()["token"]

    assert token_a != token_b

    with get_session_factory()() as session:
        a = authenticate_token(session, token_a, "mcp")
        b = authenticate_token(session, token_b, "mcp")

        assert a.user_id != b.user_id

        user = session.get(User, a.user_id)

        assert user.is_evaluation
        assert user.profile.diet == "jain"
        assert user.profile.default_budget_paise == 30000
        assert user.profile.latitude == 17.4

    assert client.get("/api/auth/me", headers=bearer(token_a)).status_code == 401


def test_signup_login_and_logout(client, auth_city):
    payload = signup_data(auth_city)

    signup = client.post("/api/auth/signup", json=payload)
    assert signup.status_code == 201

    token = signup.json()["token"]

    me = client.get("/api/auth/me", headers=bearer(token))
    assert me.status_code == 200
    assert me.json()["profile"]["allergens"] == ["peanut"]
    assert me.json()["profile"]["budget"] == 500

    duplicate = client.post("/api/auth/signup", json=payload)
    assert duplicate.status_code == 409

    wrong_password = client.post(
        "/api/auth/login",
        json={
            "email": payload["email"],
            "password": "wrong-password",
        },
    )

    assert wrong_password.status_code == 401

    login = client.post(
        "/api/auth/login",
        json={
            "email": payload["email"],
            "password": payload["password"],
        },
    )

    assert login.status_code == 200

    assert client.post("/api/auth/logout", headers=bearer(token)).status_code == 204

    assert client.get("/api/auth/me", headers=bearer(token)).status_code == 401

    assert (
        client.get(
            "/api/auth/me",
            headers=bearer(login.json()["token"]),
        ).status_code
        == 200
    )


def test_profile_update_isolation(client, auth_city):
    first = client.post("/api/auth/signup", json=signup_data(auth_city))
    second = client.post("/api/auth/signup", json=signup_data(auth_city))

    assert first.status_code == 201
    assert second.status_code == 201

    token_a = first.json()["token"]
    token_b = second.json()["token"]

    me_a = client.get("/api/auth/me", headers=bearer(token_a)).json()
    me_b = client.get("/api/auth/me", headers=bearer(token_b)).json()

    assert me_a["user_id"] != me_b["user_id"]

    updated = profile_data(auth_city)
    updated["diet"] = "jain"
    updated["budget"] = 250
    updated["allergens"] = ["dairy", "sesame"]

    response = client.put(
        "/api/auth/profile",
        headers=bearer(token_a),
        json=updated,
    )

    assert response.status_code == 200
    assert response.json()["diet"] == "jain"
    assert response.json()["version"] == 2
    assert response.json()["allergens"] == ["dairy", "sesame"]

    unchanged = client.get("/api/auth/me", headers=bearer(token_b)).json()

    assert unchanged["profile"]["diet"] == "veg"
    assert unchanged["profile"]["budget"] == 500

    updated["user_id"] = me_b["user_id"]

    assert (
        client.put(
            "/api/auth/profile",
            headers=bearer(token_a),
            json=updated,
        ).status_code
        == 422
    )


def test_mcp_token_scope(client, auth_city):
    signup = client.post("/api/auth/signup", json=signup_data(auth_city))
    assert signup.status_code == 201

    api_token = signup.json()["token"]

    response = client.post("/api/auth/mcp-token", headers=bearer(api_token))

    assert response.status_code == 200

    mcp_token = response.json()["token"]

    with get_session_factory()() as session:
        api = authenticate_token(session, api_token, "api")
        mcp = authenticate_token(session, mcp_token, "mcp")

        assert api.user_id == mcp.user_id

    assert client.get("/api/auth/me", headers=bearer(mcp_token)).status_code == 401


def test_invalid_requests_and_secret_redaction(client, auth_city):
    invalid = {
        "diet": "veg",
        "allergens": [123],
        "city": auth_city,
        "budget": 500,
    }

    assert client.post("/api/eval/token", json=invalid).status_code == 422

    invalid["allergens"] = []
    invalid.pop("budget")

    assert client.post("/api/eval/token", json=invalid).status_code == 422

    payload = signup_data(auth_city)
    payload["password"] = "secret123"

    response = client.post("/api/auth/signup", json=payload)

    assert response.status_code == 422
    assert "secret123" not in response.text
    assert client.get("/api/auth/me").status_code == 401
