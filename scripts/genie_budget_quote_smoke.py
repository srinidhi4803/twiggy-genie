import sys
import time
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx2
from sqlalchemy import func, select

from backend.auth.security import authenticate_token
from backend.config import get_settings
from backend.db import get_session_factory
from backend.genie.controller import run_turn
from backend.genie.providers.factory import open_model_session
from backend.genie.schemas import ConversationContext, TurnRequest
from backend.genie.state import begin_turn, create_conversation, read_events
from backend.models import GenieConversation, GenieTurn, Order
from scripts.mcp_live_smoke import (
    cleanup_test_users,
    run_live_verification,
)


async def verify_ollama_workflow(base_url):
    settings = get_settings()

    assert settings.genie_model_provider == "ollama", (
        "This test requires the local Ollama provider."
    )

    print("Provider:", settings.genie_model_provider)
    print("Model:", settings.genie_model_name)

    tokens = []
    model_calls = 0

    @asynccontextmanager
    async def counted_model(**kwargs):
        nonlocal model_calls
        model_calls += 1

        async with open_model_session(**kwargs) as model:
            yield model

    @asynccontextmanager
    async def forbidden_model(**kwargs):
        raise AssertionError("Unexpected additional LLM invocation")
        yield

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=15,
        ) as http:
            response = await http.post(
                "/api/eval/token",
                json={
                    "diet": "veg",
                    "allergens": [],
                    "city": "Pune",
                    "budget": 400,
                },
            )

            response.raise_for_status()
            token = response.json()["token"]
            tokens.append(token)

        with get_session_factory().begin() as session:
            principal = authenticate_token(session, token, "mcp")
            user_id = principal.user_id

            conversation_id = create_conversation(
                session,
                user_id,
            ).id

        endpoint = f"{base_url}/mcp"

        async def submit(message, factory):
            with get_session_factory().begin() as session:
                lease = begin_turn(
                    session,
                    user_id,
                    conversation_id,
                    TurnRequest(
                        client_request_id=uuid4(),
                        message=message,
                    ),
                ).lease

            print(f"\nUser: {message}", flush=True)

            started = time.perf_counter()

            result = await run_turn(
                lease,
                endpoint=endpoint,
                model_factory=factory,
                structured_workflows=True,
            )

            elapsed = time.perf_counter() - started

            with get_session_factory().begin() as session:
                turn = session.get(GenieTurn, lease.turn_id)

                conversation = session.get(
                    GenieConversation,
                    conversation_id,
                )

                context = ConversationContext.model_validate(conversation.context_state)

                events = read_events(
                    session,
                    user_id,
                    conversation_id,
                    lease.turn_id,
                )

                names = [
                    event.payload["name"] for event in events if event.event_type == "tool_started"
                ]

                usage = {
                    "provider": turn.model_provider,
                    "model": turn.model_name,
                    "input_tokens": turn.input_tokens,
                    "output_tokens": turn.output_tokens,
                }

            print(f"Genie: {result.text}", flush=True)
            print("Status:", result.status, result.kind)
            print("Tools:", names)
            print("Usage:", usage)
            print(f"Observed turn duration: {elapsed:.2f} seconds")

            if context.intent_execution is not None:
                print(
                    "Plan:",
                    context.intent_execution.plan.model_dump_json(exclude_none=True),
                )

            assert result.status == "COMPLETED", result

            return result, context, names, usage

        from backend.cart.service import view_cart
        from backend.catalogue.schemas import SearchFilters
        from backend.catalogue.search import eligible_candidates
        from backend.models import UserProfile

        # Verify actual catalogue availability independently.
        with get_session_factory().begin() as session:
            candidates, _ = eligible_candidates(
                session,
                user_id,
                SearchFilters(
                    query="paneer biryani",
                    quantity=10,
                    diet="veg",
                    sort="price",
                ),
                price_quote=True,
            )

            print("\n===== ACTUAL CATALOGUE PRICES =====")
            print("Eligible matching dishes:", len(candidates))

            for candidate in candidates[:3]:
                print(
                    candidate.restaurant.name,
                    candidate.dish.name,
                    "INR",
                    candidate.dish.line_total_paise / 100,
                )

        explicit_budget = "--explicit-budget" in sys.argv
        quoted_dish_id = None
        requested_cap = None

        if candidates and not explicit_budget:
            message = "order 10 paneer biryanis for the office"

        else:
            with get_session_factory().begin() as session:
                available, _ = eligible_candidates(
                    session,
                    user_id,
                    SearchFilters(
                        quantity=10,
                        diet="veg",
                        sort="rating",
                    ),
                    price_quote=True,
                )

                suitable = [
                    candidate for candidate in available if candidate.dish.line_total_paise > 200000
                ]

                assert suitable, "No eligible high-value dish found"

                candidate = suitable[0]

                quoted_dish_id = candidate.dish.id

                message = f"Order 10 {candidate.dish.name} from {candidate.restaurant.name}"

                print("Available dish:", candidate.dish.name)
                print("Actual total INR:", candidate.dish.line_total_paise / 100)

                if explicit_budget:
                    requested_cap = ((candidate.dish.line_total_paise + 99) // 100) + 100

                    message += f" under INR {requested_cap}"

                    print("Explicit prompt budget INR:", requested_cap)

        result, context, names, _usage = await submit(
            message,
            counted_model,
        )

        assert model_calls == 1
        assert names.count("search_restaurants") == 1
        assert "place_order" not in names

        if explicit_budget:
            assert result.kind == "CHECKOUT_PREVIEW", result.text
            assert context.pending_budget_quote is None
            assert "add_to_cart" in names

            expected_dish_id = quoted_dish_id
            expected_budget = requested_cap

            print("PASS: Explicit prompt budget took precedence")
            print("PASS: No redundant budget approval required")

        else:
            quote = context.pending_budget_quote

            assert quote is not None
            assert quote.quantity == 10
            assert quote.original_budget_paise == 40000
            assert quote.total_paise > 40000
            assert "add_to_cart" not in names

            with get_session_factory().begin() as session:
                cart = view_cart(session, user_id)

                assert not cart.items
                assert cart.budget_paise == 40000

            expected_dish_id = quote.option.resource_id
            expected_budget = quote.proposed_budget

            result, context, names, _usage = await submit(
                "yes",
                forbidden_model,
            )

            print("PASS: Budget approval resumed without LLM")

        assert result.kind == "CHECKOUT_PREVIEW"
        assert context.pending_budget_quote is None

        preview = result.payload
        cart = preview["cart"]

        assert len(cart["items"]) == 1
        assert cart["items"][0]["dish_id"] == expected_dish_id
        assert cart["items"][0]["quantity"] == 10
        assert cart["total_paise"] <= expected_budget * 100
        assert cart["budget_paise"] == expected_budget * 100
        assert "confirmation_id" not in preview

        with get_session_factory().begin() as session:
            count = session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            )

            assert count == 0

        print("PASS: Checkout preview verified before order authorization")

        result, _, names, _usage = await submit(
            "yes",
            forbidden_model,
        )

        if cart["total_paise"] > 200000:
            assert result.kind == "HIGH_VALUE_CONFIRMATION"
            assert "place_order" not in names

            with get_session_factory().begin() as session:
                count = session.scalar(
                    select(func.count()).select_from(Order).where(Order.user_id == user_id)
                )

                assert count == 0

            print("PASS: Additional high-value confirmation required")

            result, _, names, _usage = await submit(
                "yes",
                forbidden_model,
            )
        else:
            print(
                "NOTICE: Actual cart total is below INR 2000. "
                "Second confirmation is not applicable."
            )

        assert result.kind == "ORDER_PLACED"
        assert "place_order" in names

        with get_session_factory().begin() as session:
            count = session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            )

            assert count == 1

            profile = session.get(UserProfile, user_id)
            final_cart = view_cart(session, user_id)

            assert profile.default_budget_paise == 40000
            assert final_cart.budget_paise == 40000
            assert not final_cart.items

        assert model_calls == 1

        print("PASS: Exactly one order placed")
        print("PASS: Original profile budget preserved")
        print("PASS: Temporary budget authorization removed")
        print("Total model invocations:", model_calls)
        print("PASS: COMPLETE REAL BUDGET CONFLICT WORKFLOW")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_ollama_workflow)
