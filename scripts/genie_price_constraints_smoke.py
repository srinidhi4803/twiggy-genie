"""Live, isolated regression for RC11C monetary comparison semantics."""

import asyncio

import httpx2

from backend.config import get_settings
from backend.db import get_engine
from evals.run import execute_turn, issue_evaluation_api_token
from evals.scoring import completed_tools, search_candidates
from scripts.mcp_live_smoke import cleanup_test_users, run_live_verification

tokens = []


async def verify(base_url):
    settings = get_settings()
    original_url = settings.genie_mcp_url
    settings.genie_mcp_url = base_url + "/mcp"
    try:
        async with httpx2.AsyncClient(base_url=base_url, timeout=30) as http:
            async def search(message, budget, low, high, *, quantity=1, expect=None):
                r = await http.post("/api/eval/token", json={
                    "diet": "veg", "allergens": ["peanut"],
                    "city": "Bengaluru", "budget": budget,
                })
                r.raise_for_status()
                token = r.json()["token"]
                tokens.append(token)
                uid, api_token = await asyncio.to_thread(issue_evaluation_api_token, token)
                headers = {"Authorization": f"Bearer {api_token}"}
                r = await http.post("/api/genie/conversations", headers=headers)
                r.raise_for_status()
                trace = await execute_turn(
                    http, "/api/genie/conversations/" + r.json()["id"],
                    headers, uid, {"action": "MESSAGE", "message": message},
                )
                print("USER:", message, "\nGENIE:", trace.turn["assistant_message"])
                assert trace.turn["status"] == "COMPLETED"
                assert trace.turn["model_provider"] is None, "Price-only browse should not invoke LLM"
                assert not trace.orders and not trace.cart["items"], "Read-only search changed commerce state"
                results = [result for name, result in completed_tools(trace) if name == "search_restaurants"]
                assert results, "Expected actual MCP search, not a budget clarification"
                candidates = [d for _, d in search_candidates(trace)]
                if expect is not None:
                    assert bool(candidates) == expect, candidates
                for dish in candidates:
                    assert dish["quantity"] == quantity
                    assert low <= dish["line_total_paise"] <= high
                    assert dish["line_total_paise"] <= budget * 100
                    assert "peanut" not in dish["allergens"]
                    assert dish["veg_type"] == "veg"
                if not candidates:
                    answer = trace.turn["assistant_message"].casefold()
                    assert "couldn't find" in answer and "inr" in answer, answer
                print("PASS:", message, "returned", len(candidates), "eligible candidates")

            await search("Find something for exactly 272 rupees", 1000, 27200, 27200, expect=True)
            await search("Find something for exactly 600 rupees", 1000, 60000, 60000)
            await search("Find something between ₹250 and ₹300", 1000, 25000, 30000, expect=True)
            await search("Find something around ₹272", 1000, 24480, 29920, expect=True)
            await search("Find something for exactly 544 rupees for two", 1000, 54400, 54400,
                         quantity=2, expect=True)
            await search("Find something for exactly 272 rupees", 200, 27200, 27200, expect=False)
            print("PASS: Exact/no-match, range, approximate, quantity and spending-cap protection")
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
