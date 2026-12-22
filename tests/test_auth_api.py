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


def test_genie_conversation_user_isolation(client, auth_city):
    assert client.get("/api/genie/conversations").status_code == 401

    first = client.post(
        "/api/auth/signup",
        json=signup_data(auth_city),
    ).json()["token"]

    second = client.post(
        "/api/auth/signup",
        json=signup_data(auth_city),
    ).json()["token"]

    created = client.post(
        "/api/genie/conversations",
        headers=bearer(first),
    )

    assert created.status_code == 201

    conversation_id = created.json()["id"]

    assert (
        client.get(
            "/api/genie/conversations",
            headers=bearer(second),
        ).json()
        == []
    )

    foreign = client.get(
        f"/api/genie/conversations/{conversation_id}",
        headers=bearer(second),
    )

    assert foreign.status_code == 404

    foreign_turn = client.post(
        f"/api/genie/conversations/{conversation_id}/turns",
        headers=bearer(second),
        json={
            "client_request_id": str(uuid4()),
            "message": "Find food",
        },
    )

    assert foreign_turn.status_code == 404


def test_genie_stream_and_idempotent_submission(
    client,
    auth_city,
    monkeypatch,
):
    from backend.genie.state import (
        append_event,
        finish_turn,
    )

    executions = []

    async def fake_run_turn(lease):
        executions.append(lease.turn_id)

        with get_session_factory().begin() as session:
            append_event(
                session,
                lease,
                "tool_started",
                {
                    "call_id": "test-call",
                    "name": "search_restaurants",
                    "mutating": False,
                },
            )

            append_event(
                session,
                lease,
                "tool_completed",
                {
                    "call_id": "test-call",
                    "name": "search_restaurants",
                    "result": {"restaurants": []},
                },
            )

            finish_turn(
                session,
                lease,
                assistant_message="No matching dishes found.",
            )

    monkeypatch.setattr(
        "backend.genie.router.run_turn",
        fake_run_turn,
    )

    token = client.post(
        "/api/auth/signup",
        json=signup_data(auth_city),
    ).json()["token"]

    headers = bearer(token)

    created = client.post(
        "/api/genie/conversations",
        headers=headers,
    )

    conversation_id = created.json()["id"]

    base = f"/api/genie/conversations/{conversation_id}"

    body = {
        "client_request_id": str(uuid4()),
        "message": "Find food",
    }

    submitted = client.post(
        base + "/turns",
        headers=headers,
        json=body,
    )

    assert submitted.status_code == 202
    turn_id = submitted.json()["turn_id"]

    stream = client.get(
        f"{base}/turns/{turn_id}/events",
        headers=headers,
    )

    assert stream.status_code == 200
    assert "text/event-stream" in stream.headers["content-type"]
    assert "event: tool_started" in stream.text
    assert "event: tool_completed" in stream.text
    assert "event: assistant_message" in stream.text
    assert "event: turn_completed" in stream.text

    replay = client.post(
        base + "/turns",
        headers=headers,
        json=body,
    )

    assert replay.status_code == 202
    assert replay.json()["replayed"] is True
    assert replay.json()["turn_id"] == turn_id
    assert len(executions) == 1

    conflict = client.post(
        base + "/turns",
        headers=headers,
        json={
            **body,
            "message": "Different request",
        },
    )

    assert conflict.status_code == 409

    resumed = client.get(
        f"{base}/turns/{turn_id}/events",
        headers={
            **headers,
            "Last-Event-ID": "2",
        },
    )

    assert "event: turn_started" not in resumed.text
    assert "event: turn_completed" in resumed.text

    history = client.get(base, headers=headers)

    assert history.status_code == 200
    assert history.json()["turns"][0]["status"] == "COMPLETED"
    assert history.json()["turns"][0]["assistant_message"] == ("No matching dishes found.")


def test_genie_rejects_foreign_event_stream(client, auth_city):
    from backend.genie.schemas import TurnRequest
    from backend.genie.state import begin_turn, finish_turn

    first = client.post(
        "/api/auth/signup",
        json=signup_data(auth_city),
    ).json()["token"]

    second = client.post(
        "/api/auth/signup",
        json=signup_data(auth_city),
    ).json()["token"]

    conversation = client.post(
        "/api/genie/conversations",
        headers=bearer(first),
    ).json()

    from uuid import UUID

    conversation_id = UUID(conversation["id"])

    with get_session_factory().begin() as session:
        principal = authenticate_token(
            session,
            first,
            "api",
        )

        claim = begin_turn(
            session,
            principal.user_id,
            conversation_id,
            TurnRequest(
                client_request_id=uuid4(),
                message="Hello",
            ),
        )

        finish_turn(
            session,
            claim.lease,
            assistant_message="Hello!",
        )

    result = client.get(
        f"/api/genie/conversations/{conversation_id}/turns/{claim.turn_id}/events",
        headers=bearer(second),
    )

    assert result.status_code == 404


def test_genie_api_recovers_expired_execution(client, auth_city):
    from datetime import timedelta
    from uuid import UUID

    from backend.genie.schemas import TurnRequest
    from backend.genie.state import begin_turn, database_now
    from backend.models import GenieTurn

    token = client.post(
        "/api/auth/signup",
        json=signup_data(auth_city),
    ).json()["token"]

    headers = bearer(token)

    conversation = client.post(
        "/api/genie/conversations",
        headers=headers,
    ).json()

    conversation_id = UUID(conversation["id"])

    with get_session_factory().begin() as session:
        principal = authenticate_token(session, token, "api")

        claim = begin_turn(
            session,
            principal.user_id,
            conversation_id,
            TurnRequest(
                client_request_id=uuid4(),
                message="Find food",
            ),
        )

        turn = session.get(GenieTurn, claim.turn_id)
        turn.lease_expires_at = database_now(session) - timedelta(seconds=1)

    recovered = client.post(
        f"/api/genie/conversations/{conversation_id}/turns/{claim.turn_id}/recover",
        headers=headers,
    )

    assert recovered.status_code == 200
    assert recovered.json()["status"] == "INTERRUPTED"


def test_public_catalogue_options(client, auth_city):
    response = client.get("/api/catalogue/options")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"

    data = response.json()

    assert set(data) == {"cities", "allergens"}

    city = next(item for item in data["cities"] if item["name"] == auth_city)

    assert city["latitude"] == pytest.approx(17.4)
    assert city["longitude"] == pytest.approx(78.4)
    assert data["allergens"] == sorted(set(data["allergens"]))


def test_workspace_requires_authentication(client, auth_city):
    anonymous = client.get("/api/genie/workspace")
    assert anonymous.status_code == 401

    signup = client.post("/api/auth/signup", json=signup_data(auth_city))
    assert signup.status_code == 201

    response = client.get(
        "/api/genie/workspace",
        headers=bearer(signup.json()["token"]),
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "checkout": None,
        "running_turn": None,
        "orders": [],
    }
