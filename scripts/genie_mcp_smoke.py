from uuid import uuid4

import httpx2

from backend.auth.security import authenticate_token
from backend.db import get_session_factory
from backend.genie.consent import apply_user_consent
from backend.genie.dispatch import execute_authorized_checkout
from backend.genie.executor import GenieToolExecutor
from backend.genie.mcp_client import connect_for_turn
from backend.genie.schemas import TurnRequest
from backend.genie.state import (
    GenieError,
    begin_turn,
    create_conversation,
    finish_turn,
    read_events,
)
from scripts.mcp_live_smoke import (
    cleanup_test_users,
    issue_test_token,
    run_live_verification,
)


async def verify_genie_executor(base_url):
    tokens = []

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=15,
        ) as http:
            token = await issue_test_token(
                http,
                tokens,
                300,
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

            claim = begin_turn(
                session,
                principal.user_id,
                conversation.id,
                TurnRequest(
                    client_request_id=uuid4(),
                    message=("Find vegetarian food under INR 300 within 30 minutes, no peanuts"),
                ),
            )

        async with connect_for_turn(
            claim.lease,
            endpoint=f"{base_url}/mcp",
        ) as (client, specifications):
            executor = GenieToolExecutor(
                claim.lease,
                client,
                specifications,
            )

            names = {tool.name for tool in executor.model_tools()}

            assert len(names) == 8
            assert "place_order" not in names

            print("PASS: place_order excluded from LLM tool interface")

            try:
                await executor.execute(
                    "place_order",
                    {"confirmation_id": "x" * 43},
                )
            except GenieError as exc:
                assert exc.code == "TOOL_NOT_AUTHORIZED"
            else:
                raise AssertionError("Unauthorized order accepted")

            search = await executor.execute(
                "search_restaurants",
                {
                    "budget": 300,
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "max_eta_minutes": 30,
                },
            )

            assert search.ok

            selected = search.data["restaurants"][0]["matching_dishes"][0]

            print(
                "Selected:",
                selected["name"],
                selected["price_rupees"],
            )

            cart = await executor.execute(
                "add_to_cart",
                {"dish_id": selected["id"]},
            )

            assert cart.ok
            assert cart.data["total_paise"] <= 30000

            print("PASS: Automatic cart version and constraint enforcement")

            preview = await executor.execute(
                "preview_order",
                {},
            )

            assert preview.ok
            assert "confirmation_id" not in preview.data
            assert preview.data["checkout_id"]
            assert preview.data["consent_status"] == "AWAITING_CONFIRMATION"

            print("PASS: Encrypted preview, raw credential withheld from model")

        with get_session_factory().begin() as session:
            finish_turn(
                session,
                claim.lease,
                assistant_message="Please review and confirm your order.",
            )

        with get_session_factory().begin() as session:
            approval_claim = begin_turn(
                session,
                claim.lease.user_id,
                claim.lease.conversation_id,
                TurnRequest(
                    client_request_id=uuid4(),
                    message="yes",
                ),
            )

        approval_lease = approval_claim.lease
        assert approval_lease is not None

        with get_session_factory().begin() as session:
            authorization = apply_user_consent(
                session,
                approval_lease,
            )

        assert authorization.status == "AUTHORIZED"
        assert authorization.checkout_id is not None

        print("PASS: Explicit user confirmation authorized")

        async with connect_for_turn(
            approval_lease,
            endpoint=f"{base_url}/mcp",
        ) as (checkout_client, _):
            outcome = await execute_authorized_checkout(
                approval_lease,
                checkout_client,
                authorization.checkout_id,
            )

        assert outcome.ok, outcome.error_code
        assert outcome.data["order_id"]

        print("Verified order:", outcome.data["order_id"])
        print("PASS: Trusted checkout through live MCP")

        with get_session_factory().begin() as session:
            finish_turn(
                session,
                approval_lease,
                assistant_message="Your simulated order has been placed.",
            )

        print("PASS: Authorized checkout turn completed")

        with get_session_factory()() as session:
            events = read_events(
                session,
                principal.user_id,
                conversation.id,
                claim.turn_id,
            )

            assert len(events) >= 10

            print("Persisted events:", len(events))
            print("PASS: Durable authenticated Genie tool execution")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_genie_executor)
