import json
from uuid import uuid4

import httpx2

from backend.auth.security import (
    authenticate_token,
    issue_access_token,
)
from backend.config import get_settings
from backend.db import get_session_factory
from backend.models import User
from scripts.mcp_live_smoke import (
    cleanup_test_users,
    issue_test_token,
    run_live_verification,
)


async def receive_events(http, path, headers):
    events = []
    cursor = 0

    async with http.stream(
        "GET",
        path,
        headers=headers,
        timeout=120,
    ) as response:
        response.raise_for_status()

        assert "text/event-stream" in response.headers["content-type"]

        async for line in response.aiter_lines():
            if not line.startswith("data: "):
                continue

            event = json.loads(line[6:])

            assert "sequence" in event, event
            assert event["sequence"] > cursor

            cursor = event["sequence"]
            events.append(event)

            event_type = event["event_type"]
            payload = event["payload"]

            if event_type in {
                "tool_started",
                "tool_completed",
                "tool_failed",
            }:
                print(
                    event_type,
                    payload.get("name"),
                    flush=True,
                )

            elif event_type == "assistant_message":
                print("\nGenie:", payload["text"], flush=True)

            else:
                print(event_type, flush=True)

    assert events
    assert events[-1]["event_type"] == "turn_completed"

    return events


async def verify_genie_api(base_url):
    tokens = []
    settings = get_settings()
    original_endpoint = settings.genie_mcp_url

    # Route the temporary live API's agent to its own MCP endpoint.
    settings.genie_mcp_url = f"{base_url}/mcp"

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=30,
        ) as http:
            mcp_token = await issue_test_token(
                http,
                tokens,
                300,
            )

            with get_session_factory().begin() as session:
                principal = authenticate_token(
                    session,
                    mcp_token,
                    "mcp",
                )

                user = session.get(User, principal.user_id)

                api_token = issue_access_token(
                    session,
                    user,
                    "api",
                ).token

            headers = {"Authorization": f"Bearer {api_token}"}

            created = await http.post(
                "/api/genie/conversations",
                headers=headers,
            )

            created.raise_for_status()

            conversation_id = created.json()["id"]

            base = f"/api/genie/conversations/{conversation_id}"

            print("PASS: Authenticated HTTP conversation created")

            body = {
                "client_request_id": str(uuid4()),
                "message": (
                    "I want to order one vegetarian dosa under INR 300, "
                    "without peanuts, arriving within 30 minutes. "
                    "Find an eligible dish, add it to my cart and "
                    "show me the checkout preview."
                ),
            }

            submission = await http.post(
                base + "/turns",
                headers=headers,
                json=body,
            )

            submission.raise_for_status()

            first_turn = submission.json()["turn_id"]

            print("PASS: HTTP message accepted")

            events = await receive_events(
                http,
                f"{base}/turns/{first_turn}/events",
                headers,
            )

            previews = [
                event["payload"] for event in events if event["event_type"] == "checkout_preview"
            ]

            assert len(previews) == 1

            preview = previews[0]
            checkout_id = preview["checkout_id"]
            cart = preview["preview"]["cart"]

            assert cart["total_paise"] <= 30000
            assert len(cart["items"]) == 1
            assert "peanut" not in cart["items"][0]["allergens"]
            assert cart["items"][0]["veg_type"] == "veg"

            assert not any(event["event_type"] == "order_placed" for event in events)

            print("PASS: Real model-created checkout preview via SSE")

            repeated = await http.post(
                base + "/turns",
                headers=headers,
                json=body,
            )

            repeated.raise_for_status()

            assert repeated.json()["replayed"] is True
            assert repeated.json()["turn_id"] == first_turn

            print("PASS: Duplicate HTTP request not reexecuted")

            resumed = await http.get(
                f"{base}/turns/{first_turn}/events",
                headers={
                    **headers,
                    "Last-Event-ID": str(events[-1]["sequence"]),
                },
            )

            resumed.raise_for_status()

            assert "event: tool_started" not in resumed.text

            print("PASS: SSE reconnect avoids duplicate events")

            confirmed = await http.post(
                base + "/turns",
                headers=headers,
                json={
                    "client_request_id": str(uuid4()),
                    "action": "CONFIRM_CHECKOUT",
                    "target_checkout_id": checkout_id,
                },
            )

            confirmed.raise_for_status()

            confirmation_turn = confirmed.json()["turn_id"]

            final_events = await receive_events(
                http,
                f"{base}/turns/{confirmation_turn}/events",
                headers,
            )

            orders = [
                event["payload"] for event in final_events if event["event_type"] == "order_placed"
            ]

            assert len(orders) == 1

            order_id = orders[0]["order_id"]

            tracked = await http.get(
                f"/api/orders/{order_id}",
                headers=headers,
            )

            tracked.raise_for_status()

            assert tracked.json()["order_id"] == order_id
            assert tracked.json()["total_paise"] == cart["total_paise"]

            history = await http.get(base, headers=headers)
            history.raise_for_status()

            turns = history.json()["turns"]

            assert len(turns) == 2
            assert all(turn["status"] == "COMPLETED" for turn in turns)

            assert turns[0]["model_provider"]
            assert turns[1]["model_provider"] is None

            print("PASS: Explicit HTTP confirmation placed the order")
            print("PASS: Order tracking and conversation history")
            print("PASS: End-to-end live HTTP and SSE workflow")

    finally:
        settings.genie_mcp_url = original_endpoint
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_genie_api)
