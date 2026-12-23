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
    issue_test_token,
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
            token = await issue_test_token(http, tokens, 600)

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

        result, context, names, usage = await submit(
            "Please order one vegetarian South Indian dish "
            "under INR 350, without peanuts, arriving within "
            "35 minutes. Choose for me and preview checkout.",
            counted_model,
        )

        assert model_calls == 1
        assert usage["provider"] == "ollama"

        print("PASS: Genuine semantic interpretation")

        # If the model proposes guided discovery or several
        # eligible options, follow the normal selection flow.
        if result.kind == "CLARIFICATION":
            execution = context.intent_execution

            assert execution is not None, result.text
            assert execution.status == "WAITING_FOR_INPUT", result.text
            assert execution.pending.kind == "choice"
            assert execution.pending.resume_plan, result.text

            result, context, _, _ = await submit(
                "first",
                forbidden_model,
            )

            print("PASS: Selection resumed without another LLM invocation")

        assert result.kind == "CHECKOUT_PREVIEW", result.text
        assert context.intent_execution.status == "COMPLETED"
        assert model_calls == 1

        preview = result.payload
        cart = preview["cart"]

        assert len(cart["items"]) == 1
        assert cart["items"][0]["quantity"] == 1
        assert cart["total_paise"] <= 35000
        assert cart["eta_minutes"] <= 35

        assert all(
            item["veg_type"] == "veg" and "peanut" not in item["allergens"]
            for item in cart["items"]
        )

        assert "confirmation_id" not in preview

        with get_session_factory().begin() as session:
            count = session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            )

            assert count == 0

        print("PASS: All order constraints verified against actual cart")
        print("PASS: No order placed before explicit consent")

        result, _, names, usage = await submit(
            "yes",
            forbidden_model,
        )

        assert result.kind == "ORDER_PLACED"
        assert "place_order" in names
        assert usage["provider"] is None

        with get_session_factory().begin() as session:
            count = session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            )

            assert count == 1

        assert model_calls == 1

        print("PASS: Trusted controller placed exactly one simulated order")
        print("Total model invocations:", model_calls)
        print("PASS: Complete real Ollama-LangChain-LangGraph-MCP workflow")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_ollama_workflow)
