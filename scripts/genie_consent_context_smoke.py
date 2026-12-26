"""Local live verification of contextual acknowledgements and consent boundaries."""

import asyncio

import httpx2
from mcp import Client
from mcp.client.oauth import BearerAuth

from backend.config import get_settings
from backend.db import get_engine
from evals.run import execute_turn, issue_evaluation_api_token
from scripts.mcp_live_smoke import call, cleanup_test_users, run_live_verification

tokens = []


async def verify(base_url):
    settings = get_settings()
    original_url = settings.genie_mcp_url
    settings.genie_mcp_url = base_url + "/mcp"
    try:
        async with httpx2.AsyncClient(base_url=base_url, timeout=30) as http:

            async def new_case(budget, quantity=0):
                r = await http.post(
                    "/api/eval/token",
                    json={
                        "diet": "veg",
                        "allergens": ["peanut"],
                        "city": "Bengaluru",
                        "budget": budget,
                    },
                )
                r.raise_for_status()
                token = r.json()["token"]
                tokens.append(token)
                uid, api_token = await asyncio.to_thread(issue_evaluation_api_token, token)
                headers = {"Authorization": f"Bearer {api_token}"}
                r = await http.post("/api/genie/conversations", headers=headers)
                r.raise_for_status()
                if quantity:
                    async with Client(
                        base_url + "/mcp", auth=BearerAuth(token), mode="auto"
                    ) as mcp:
                        await call(
                            mcp, "add_to_cart", {"dish_id": "D2114", "quantity": quantity}
                        )
                return uid, headers, "/api/genie/conversations/" + r.json()["id"]

            async def send(case, message, *, no_model=True):
                uid, headers, path = case
                trace = await execute_turn(
                    http, path, headers, uid, {"action": "MESSAGE", "message": message}
                )
                print("USER:", message, "\nGENIE:", trace.turn["assistant_message"])
                assert trace.turn["status"] == "COMPLETED"
                if no_model:
                    assert trace.turn["model_provider"] is None, "Unexpected model invocation"
                return trace

            case = await new_case(1000, 1)
            trace = await send(case, "checkout")
            assert trace.checkout["status"] == "AWAITING_CONFIRMATION"
            trace = await send(case, "okay")
            assert len(trace.orders) == 1
            assert trace.orders[0]["total_paise"] == 27200
            trace = await send(case, "OK!")
            assert len(trace.orders) == 1, "Repeated acknowledgement duplicated the order"
            print("PASS: Normal checkout, okay and duplicate-order protection")

            case = await new_case(3500, 8)
            trace = await send(case, "checkout")
            assert trace.checkout["status"] == "AWAITING_CONFIRMATION"
            trace = await send(case, "okay")
            assert not trace.orders
            assert trace.checkout["status"] == "AWAITING_HIGH_VALUE_CONFIRMATION"
            trace = await send(case, "sure")
            assert len(trace.orders) == 1
            assert trace.orders[0]["total_paise"] == 217600
            print("PASS: Two distinct high-value approvals remain mandatory")

            case = await new_case(300, 1)
            trace = await send(case, "make it two")
            assert not trace.orders and trace.cart["total_paise"] == 27200
            trace = await send(case, "alright")
            assert not trace.orders and trace.cart["total_paise"] == 54400
            assert trace.cart["budget_paise"] == 54400
            trace = await send(case, "checkout")
            assert not trace.orders and trace.checkout["status"] == "AWAITING_CONFIRMATION"
            trace = await send(case, "sure")
            assert len(trace.orders) == 1 and trace.orders[0]["total_paise"] == 54400
            print("PASS: Exact cart budget approval remains separate from checkout")

            case = await new_case(1000)
            trace = await send(case, "okay")
            assert not trace.orders and not trace.cart["items"] and trace.checkout is None
            print("PASS: Standalone acknowledgement does not authorize an order")

            case = await new_case(1000, 1)
            await send(case, "checkout")
            trace = await send(case, "not now")
            assert not trace.orders and trace.cart["total_paise"] == 27200
            print("PASS: Decline preserves cart and prevents order placement")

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
