import asyncio
from uuid import uuid4

import httpx2

from backend.auth.security import authenticate_token
from backend.db import get_session_factory
from backend.genie.controller import run_turn
from backend.genie.schemas import TurnRequest
from backend.genie.state import (
    begin_turn,
    create_conversation,
    read_events,
)
from backend.models import GenieTurn
from scripts.mcp_live_smoke import (
    cleanup_test_users,
    issue_test_token,
    run_live_verification,
)


async def execute_message(
    base_url,
    user_id,
    conversation_id,
    message,
):
    print("\nUser:", message, flush=True)

    with get_session_factory().begin() as session:
        claim = begin_turn(
            session,
            user_id,
            conversation_id,
            TurnRequest(
                client_request_id=uuid4(),
                message=message,
            ),
        )

    assert claim.lease is not None

    result = await run_turn(
        claim.lease,
        endpoint=f"{base_url}/mcp",
    )

    print("Genie:", result.text, flush=True)
    print("Turn result:", result.kind, result.status)

    with get_session_factory()() as session:
        turn = session.get(GenieTurn, claim.turn_id)

        events = read_events(
            session,
            user_id,
            conversation_id,
            turn.id,
        )

        tool_names = [
            event.payload["name"] for event in events if event.event_type == "tool_started"
        ]

        print("Executed tools:", tool_names)
        print(
            "Model usage:",
            turn.model_provider,
            turn.model_name,
            turn.input_tokens,
            turn.output_tokens,
        )

    assert result.status == "COMPLETED", (
        result.kind,
        result.text,
        result.payload,
    )

    return result, tool_names


async def verify_conversation(base_url):
    tokens = []

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=15,
        ) as http:
            token = await issue_test_token(
                http,
                tokens,
                800,
            )

        with get_session_factory().begin() as session:
            principal = authenticate_token(
                session,
                token,
                "mcp",
            )

            conversation = create_conversation(
                session,
                principal.user_id,
            )

        cart, tools = await execute_message(
            base_url,
            principal.user_id,
            conversation.id,
            (
                "Find a vegetarian dosa costing under INR 300 per dish "
                "that arrives within 30 minutes, without peanuts. "
                "My overall cart budget is INR 800. "
                "Add one to my cart, but do not check out yet."
            ),
        )

        assert cart.kind == "CART"
        assert "search_restaurants" in tools
        assert "add_to_cart" in tools
        assert "place_order" not in tools
        assert len(cart.payload["items"]) == 1
        assert cart.payload["items"][0]["quantity"] == 1
        assert cart.payload["total_paise"] <= 30000

        dish_id = cart.payload["items"][0]["dish_id"]

        print("PASS: Natural-language discovery and cart addition")

        print(
            "\nWaiting 65 seconds between model-heavy test turns "
            "to respect free-tier rate limits...",
            flush=True,
        )

        await asyncio.sleep(65)

        preview, tools = await execute_message(
            base_url,
            principal.user_id,
            conversation.id,
            "Make it two, then preview the order.",
        )

        assert preview.kind == "CHECKOUT_PREVIEW"
        assert "update_cart" in tools
        assert "preview_order" in tools
        assert "place_order" not in tools

        items = preview.payload["cart"]["items"]

        assert len(items) == 1
        assert items[0]["dish_id"] == dish_id
        assert items[0]["quantity"] == 2
        assert "peanut" not in items[0]["allergens"]
        assert preview.payload["cart"]["total_paise"] <= 80000
        assert preview.payload["checkout_id"]
        assert "confirmation_id" not in preview.payload

        print("PASS: Multi-turn quantity edit")
        print("PASS: Checkout preview and explicit consent boundary")

        order, tools = await execute_message(
            base_url,
            principal.user_id,
            conversation.id,
            "yes",
        )

        assert order.kind == "ORDER_PLACED"
        assert order.payload["order_id"]
        assert order.payload["items"][0]["quantity"] == 2
        assert tools == ["place_order"]

        print("PASS: Confirmed order placed via trusted MCP controller")
        print("PASS: Complete live conversational ordering workflow")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_conversation)
