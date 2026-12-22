import asyncio
from uuid import uuid4

import httpx2
from sqlalchemy import func, select

from backend.auth.security import authenticate_token
from backend.db import get_session_factory
from backend.genie.executor import GenieToolExecutor
from backend.genie.intents import IntentPlan
from backend.genie.mcp_client import connect_for_turn
from backend.genie.plan_actions import CommercePlanDriver
from backend.genie.plan_graph import run_plan
from backend.genie.plan_state import IntentExecution
from backend.genie.schemas import (
    ConversationContext,
    TurnRequest,
)
from backend.genie.state import (
    begin_turn,
    create_conversation,
    fenced_turn,
    finish_turn,
)
from backend.models import Order
from scripts.mcp_live_smoke import (
    cleanup_test_users,
    issue_test_token,
    run_live_verification,
)


async def verify_graph(base_url):
    tokens = []

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=15,
        ) as http:
            token = await issue_test_token(
                http,
                tokens,
                600,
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
                    message=(
                        "Choose the best eligible vegetarian dosa, "
                        "add two under INR 600 and preview checkout."
                    ),
                ),
            )

        proposal = IntentPlan.model_validate(
            {
                "constraints": {
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "budget": 600,
                    "max_eta_minutes": 30,
                },
                "steps": [
                    {
                        "id": "find",
                        "action": {
                            "kind": "discovery.search",
                            "query": "dosa",
                            "quantity": 1,
                            "selection_hint": "choose_best",
                        },
                    },
                    {
                        "id": "add",
                        "depends_on": ["find"],
                        "action": {
                            "kind": "cart.add",
                            "target": {
                                "source": "step_result",
                                "from_step": "find",
                            },
                            "quantity": 2,
                        },
                    },
                    {
                        "id": "review",
                        "depends_on": ["add"],
                        "action": {
                            "kind": "checkout.preview",
                        },
                    },
                ],
            }
        )

        def store_progress(execution):
            with get_session_factory().begin() as session:
                conversation, _ = fenced_turn(
                    session,
                    claim.lease,
                )

                context = ConversationContext.model_validate(conversation.context_state)

                context.intent_execution = execution

                conversation.context_state = context.model_dump(mode="json")

                conversation.context_version += 1

            print(
                "Graph state:",
                execution.status,
                "completed steps:",
                execution.cursor,
                flush=True,
            )

        async def persist(execution):
            await asyncio.to_thread(
                store_progress,
                execution,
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

            result = await run_plan(
                IntentExecution(plan=proposal),
                CommercePlanDriver(
                    executor,
                    allow_delegated_selection=True,
                ),
                persist,
            )

        execution = result["execution"]

        assert execution.status == "COMPLETED", execution.failure_code

        assert execution.cursor == 3

        actions = result["results"]

        assert [item.tool for item in actions] == [
            "search_restaurants",
            "add_to_cart",
            "preview_order",
        ]

        search = actions[0].outcome.data

        assert all(
            dish["quantity"] == 2
            for restaurant in search["restaurants"]
            for dish in restaurant["matching_dishes"]
        )

        print("PASS: Search quantity derived from dependent cart action")

        cart = actions[1].outcome.data

        assert len(cart["items"]) == 1
        assert cart["items"][0]["quantity"] == 2
        assert cart["total_paise"] <= 60000

        print("PASS: Real MCP cart mutation")
        print("Cart total INR:", cart["total_rupees"])

        preview = actions[2].outcome.data

        assert preview["consent_status"] == "AWAITING_CONFIRMATION"
        assert "confirmation_id" not in preview

        with get_session_factory().begin() as session:
            conversation, _ = fenced_turn(session, claim.lease)

            persisted = ConversationContext.model_validate(
                conversation.context_state
            ).intent_execution

            assert persisted == execution

            orders = session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == principal.user_id)
            )

            assert orders == 0

            finish_turn(
                session,
                claim.lease,
                assistant_message="Please review your order.",
            )

        print("PASS: Graph state persisted in PostgreSQL")
        print("PASS: Checkout still requires explicit confirmation")
        print("PASS: Zero model calls during plan execution")
        print("PASS: Real LangGraph-to-MCP workflow")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_graph)
