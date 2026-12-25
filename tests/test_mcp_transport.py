from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.auth.security import authenticate_token, issue_access_token, token_digest
from backend.config import get_settings
from backend.db import get_session_factory
from backend.main import create_app
from backend.models import AccessToken, Restaurant, User, UserProfile


@pytest.fixture
def mcp_city():
    suffix = uuid4().hex[:8]

    city = f"MCP Test City {suffix}"
    restaurant_id = f"R{suffix}"

    with get_session_factory().begin() as session:
        session.add(
            Restaurant(
                id=restaurant_id,
                name="MCP Test Restaurant",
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
    with TestClient(
        create_app(),
        base_url="http://127.0.0.1:8000",
    ) as test_client:
        yield test_client


def eval_token(client, city, budget=500):
    response = client.post(
        "/api/eval/token",
        json={
            "diet": "veg",
            "allergens": [],
            "city": city,
            "budget": budget,
        },
    )

    assert response.status_code == 200

    return response.json()["token"]


def mcp_headers(token=None):
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-03-26",
    }

    if token is not None:
        headers["Authorization"] = f"Bearer {token}"

    return headers


def rpc(client, token, method, params=None):
    return client.post(
        "/mcp",
        headers=mcp_headers(token),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or {},
        },
    )


def read_cart(client, token, arguments=None):
    response = rpc(
        client,
        token,
        "tools/call",
        {
            "name": "view_cart",
            "arguments": arguments or {},
        },
    )

    assert response.status_code == 200

    result = response.json()["result"]

    assert not result.get("isError", False), result

    return result["structuredContent"]


def test_mcp_requires_authentication(client):
    for method in ("GET", "POST", "DELETE"):
        response = client.request(
            method,
            "/mcp",
            headers=mcp_headers(),
        )

        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"

    assert (
        rpc(
            client,
            "x" * 43,
            "tools/list",
        ).status_code
        == 401
    )


def test_mcp_rejects_api_audience(client, mcp_city):
    token = eval_token(client, mcp_city)

    with get_session_factory().begin() as session:
        principal = authenticate_token(session, token, "mcp")
        user = session.get(User, principal.user_id)

        api_token = issue_access_token(session, user, "api").token

    assert (
        rpc(
            client,
            api_token,
            "tools/list",
        ).status_code
        == 401
    )


def test_mcp_initialization_and_discovery(client, mcp_city):
    token = eval_token(client, mcp_city)

    initialized = rpc(
        client,
        token,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {
                "name": "twiggy-tests",
                "version": "1.0.0",
            },
        },
    )

    assert initialized.status_code == 200

    result = initialized.json()["result"]

    assert result["serverInfo"]["name"] == "Twiggy Genie"

    listing = rpc(client, token, "tools/list")

    assert listing.status_code == 200
    assert not listing.is_redirect

    tools = listing.json()["result"]["tools"]

    expected = {
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "update_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    }

    if get_settings().mcp_group_orders_enabled:
        expected.update({"plan_group_order", "apply_group_order"})

    assert {tool["name"] for tool in tools} == expected

    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["outputSchema"]["type"] == "object"
        assert "user_id" not in tool["inputSchema"].get("properties", {})
        assert "token" not in tool["inputSchema"].get("properties", {})

    by_name = {tool["name"]: tool for tool in tools}

    assert by_name["view_cart"]["annotations"]["readOnlyHint"] is True

    assert "confirmation_id" in (by_name["place_order"]["inputSchema"]["required"])

    if get_settings().mcp_group_orders_enabled:
        assert by_name["plan_group_order"]["annotations"]["readOnlyHint"] is True
        assert by_name["apply_group_order"]["annotations"]["readOnlyHint"] is False
        assert "group_plan_token" in by_name["apply_group_order"]["inputSchema"]["required"]

    assert listing.headers["cache-control"] == "no-store"


def test_mcp_returns_authenticated_cart(client, mcp_city):
    token_a = eval_token(client, mcp_city, budget=250)
    token_b = eval_token(client, mcp_city, budget=750)

    first = read_cart(client, token_a)
    second = read_cart(client, token_b)

    assert first["budget_paise"] == 25000
    assert second["budget_paise"] == 75000

    assert first["items"] == []
    assert second["items"] == []


def test_mcp_revocation_checked_on_every_request(client, mcp_city):
    token = eval_token(client, mcp_city)

    assert read_cart(client, token)["budget_paise"] == 50000

    with get_session_factory().begin() as session:
        record = session.get(AccessToken, token_digest(token))

        record.revoked_at = datetime.now(UTC)

    assert (
        rpc(
            client,
            token,
            "tools/list",
        ).status_code
        == 401
    )


def test_mcp_expired_token_rejected(client, mcp_city):
    token = eval_token(client, mcp_city)

    with get_session_factory().begin() as session:
        record = session.get(AccessToken, token_digest(token))

        now = datetime.now(UTC)

        record.created_at = now - timedelta(hours=3)
        record.expires_at = now - timedelta(hours=1)

    assert (
        rpc(
            client,
            token,
            "tools/list",
        ).status_code
        == 401
    )


def test_mcp_concurrent_user_isolation(client, mcp_city):
    token_a = eval_token(client, mcp_city, budget=200)
    token_b = eval_token(client, mcp_city, budget=650)

    tokens = [token_a, token_b] * 4

    def fetch_budget(token):
        return read_cart(client, token)["budget_paise"]

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(fetch_budget, tokens))

    assert results == [20000, 65000] * 4


def test_mcp_untrusted_origin_blocked(client, mcp_city):
    token = eval_token(client, mcp_city)

    headers = mcp_headers(token)
    headers["Origin"] = "https://untrusted.example"

    result = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {},
        },
    )

    assert result.status_code == 403
