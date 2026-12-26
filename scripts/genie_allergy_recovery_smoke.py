"""Live, isolated regression for RC11A: no allergy-context loss."""

import asyncio

import httpx2

from backend.config import get_settings
from backend.db import get_engine, get_session_factory
from backend.genie.schemas import ConversationContext
from backend.models import GenieConversation
from evals.run import execute_turn, issue_evaluation_api_token
from evals.scoring import search_candidates
from scripts.mcp_live_smoke import cleanup_test_users, run_live_verification

tokens = []


async def verify(base_url):
    settings = get_settings()
    original_url = settings.genie_mcp_url
    settings.genie_mcp_url = base_url + "/mcp"
    try:
        async with httpx2.AsyncClient(base_url=base_url, timeout=30) as http:

            async def new_case(allergens):
                r = await http.post(
                    "/api/eval/token",
                    json={
                        "diet": "veg",
                        "allergens": allergens,
                        "city": "Bengaluru",
                        "budget": 1000,
                    },
                )
                r.raise_for_status()
                token = r.json()["token"]
                tokens.append(token)
                user_id, api_token = await asyncio.to_thread(issue_evaluation_api_token, token)
                headers = {"Authorization": f"Bearer {api_token}"}
                r = await http.post("/api/genie/conversations", headers=headers)
                r.raise_for_status()
                return user_id, headers, r.json()["id"]

            async def send(case, message):
                user_id, headers, cid = case
                trace = await execute_turn(
                    http,
                    "/api/genie/conversations/" + cid,
                    headers,
                    user_id,
                    {"action": "MESSAGE", "message": message},
                )
                print("USER:", message, "\nGENIE:", trace.turn["assistant_message"])
                assert trace.turn["status"] == "COMPLETED"
                assert not trace.orders, "Order placed without checkout consent"
                return trace

            def state(case):
                from uuid import UUID

                with get_session_factory()() as session:
                    row = session.get(GenieConversation, UUID(case[2]))
                    return ConversationContext.model_validate(row.context_state)

            def check_safe_search(trace, excluded):
                candidates = list(search_candidates(trace))
                assert candidates, "Expected real eligible local catalogue results"
                assert all(not set(dish["allergens"]) & excluded for _, dish in candidates)
                assert all(
                    not set(item["allergens"]) & excluded for item in trace.cart["items"]
                )
                assert any(
                    event["event_type"] == "tool_started"
                    and event["payload"]["name"] == "search_restaurants"
                    for event in trace.events
                )

            case = await new_case([])
            trace = await send(case, "Order something without my allergy")
            assert state(case).pending_allergen_clarification is not None
            assert not list(search_candidates(trace))
            assert trace.turn["model_provider"] is None
            trace = await send(case, "Peanuts and sesame")
            assert state(case).pending_allergen_clarification is not None
            assert not list(search_candidates(trace)), "Unknown allergen was ignored"
            trace = await send(case, "Peanuts")
            check_safe_search(trace, {"peanut"})
            context = state(case)
            assert context.pending_allergen_clarification is None
            assert "peanut" in context.constraints.allergens
            assert context.intent_execution is not None
            assert "cart.add" in {
                step.action.kind for step in context.intent_execution.plan.steps
            }, "Original ordering goal was lost"
            trace = await send(case, "Find something under 600 rupees")
            check_safe_search(trace, {"peanut"})
            print("PASS: Clarification recovery, fail-closed unknown and carried exclusion")

            saved = await new_case(["peanut"])
            trace = await send(saved, "Order something without my allergy")
            check_safe_search(trace, {"peanut"})
            assert state(saved).pending_allergen_clarification is None
            print("PASS: Saved singular allergen reference resolved without repeated question")

            cancelled = await new_case([])
            await send(cancelled, "Order something without my allergy")
            await send(cancelled, "cancel request")
            assert state(cancelled).pending_allergen_clarification is None
            print("PASS: Explicit cancellation releases pending clarification")

    finally:
        settings.genie_mcp_url = original_url


def main():
    settings = get_settings()
    assert settings.genie_structured_workflows and settings.genie_goal_compiler
    assert get_engine().url.host in {"localhost", "127.0.0.1", "::1"}
    try:
        run_live_verification(verify)
    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    main()
