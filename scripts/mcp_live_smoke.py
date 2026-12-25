import asyncio
import socket
import time
from threading import Thread

import httpx2
import uvicorn
from mcp import Client
from mcp.client.oauth import BearerAuth
from sqlalchemy import delete, select

from backend.auth.security import token_digest
from backend.config import get_settings
from backend.db import get_session_factory
from backend.models import AccessToken, Order, User

EXPECTED_TOOLS = {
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


GROUP_TOOLS = {"plan_group_order", "apply_group_order"}


def expected_tools():
    return EXPECTED_TOOLS | (GROUP_TOOLS if get_settings().mcp_group_orders_enabled else set())


async def issue_test_token(http_client, tokens, budget):
    response = await http_client.post(
        "/api/eval/token",
        json={
            "diet": "veg",
            "allergens": ["peanut"],
            "city": "Bengaluru",
            "budget": budget,
        },
    )

    response.raise_for_status()

    assert set(response.json()) == {"token"}

    token = response.json()["token"]

    tokens.append(token)

    return token


async def call(client, name, arguments=None):
    result = await client.call_tool(
        name,
        arguments or {},
    )

    assert not result.is_error, result.content

    data = result.structured_content

    assert isinstance(data, dict)

    return data


async def verify_tools(client):
    listing = await client.list_tools()

    names = {tool.name for tool in listing.tools}

    assert names == expected_tools()

    print(
        f"PASS: {len(names)} tools discovered",
        flush=True,
    )


def cleanup_test_users(tokens):
    if not tokens:
        return

    digests = [token_digest(token) for token in tokens]

    with get_session_factory().begin() as session:
        user_ids = session.scalars(
            select(AccessToken.user_id).where(AccessToken.token_digest.in_(digests))
        ).all()

        session.execute(delete(Order).where(Order.user_id.in_(user_ids)))

        session.execute(
            delete(User).where(
                User.id.in_(user_ids),
                User.is_evaluation.is_(True),
            )
        )

    print("PASS: Temporary evaluation users cleaned up")


async def verify_live_server(base_url):
    tokens = []

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=15.0,
        ) as http_client:
            token_a = await issue_test_token(http_client, tokens, 300)

            token_b = await issue_test_token(http_client, tokens, 500)

        endpoint = f"{base_url}/mcp"

        async with (
            Client(
                endpoint,
                auth=BearerAuth(token_a),
                mode="auto",
            ) as modern,
            Client(
                endpoint,
                auth=BearerAuth(token_b),
                mode="legacy",
            ) as legacy,
        ):
            print("Automatic protocol:", modern.protocol_version)
            print("Legacy protocol:", legacy.protocol_version)

            assert modern.protocol_version == "2026-07-28"
            assert legacy.protocol_version.startswith("2025-")

            await verify_tools(modern)
            await verify_tools(legacy)

            cart_a, cart_b = await asyncio.gather(
                call(modern, "view_cart"),
                call(legacy, "view_cart"),
            )

            assert cart_a["budget_paise"] == 30000
            assert cart_b["budget_paise"] == 50000

            print("PASS: Independent authenticated MCP clients")

            matches = await call(
                modern,
                "search_restaurants",
                {
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "budget": 300,
                    "spice_min": 3,
                    "max_eta_minutes": 30,
                },
            )

            dishes = [
                dish
                for restaurant in matches["restaurants"]
                for dish in restaurant["matching_dishes"]
            ]

            assert dishes, "No eligible dishes found"

            for dish in dishes:
                assert dish["veg_type"] == "veg"
                assert "peanut" not in dish["allergens"]
                assert dish["price_paise"] <= 30000
                assert dish["eta_minutes"] <= 30
                assert dish["spice_level"] >= 3

            print("Eligible dishes:", len(dishes))

            selected = dishes[0]

            print(
                "Selected:",
                selected["id"],
                selected["name"],
                "INR",
                selected["price_rupees"],
                "ETA:",
                selected["eta_minutes"],
            )

            added = await call(
                modern,
                "add_to_cart",
                {
                    "dish_id": selected["id"],
                    "quantity": 1,
                    "constraints": {
                        "diet": "veg",
                        "allergens": ["peanut"],
                        "budget": 300,
                        "max_eta_minutes": 30,
                    },
                },
            )

            assert len(added["items"]) == 1

            print("PASS: Constraint-aware MCP cart addition")

            untouched = await call(legacy, "view_cart")

            assert untouched["items"] == []

            preview = await call(
                modern,
                "preview_order",
            )

            assert preview["cart"]["total_paise"] <= 30000

            # This is an automated simulated checkout test.
            order = await call(
                modern,
                "place_order",
                {
                    "confirmation_id": preview["confirmation_id"],
                },
            )

            print("PASS: Simulated order placed through MCP")

            tracked = await call(
                modern,
                "track_order",
                {"order_id": order["order_id"]},
            )

            assert tracked["order_id"] == order["order_id"]

            foreign = await legacy.call_tool(
                "track_order",
                {"order_id": order["order_id"]},
            )

            assert foreign.is_error

            print("PASS: Cross-user order tracking blocked")

            cancelled = await call(
                modern,
                "cancel_order",
                {"order_id": order["order_id"]},
            )

            assert cancelled["status"] == "CANCELLED"

            print("PASS: Order cancellation over MCP")

            if get_settings().mcp_group_orders_enabled:
                group = await call(
                    legacy,
                    "plan_group_order",
                    {
                        "request": {
                            "participants": [
                                {
                                    "participant_id": "A",
                                    "meal_type": "dinner",
                                    "spice_min": 4,
                                    "allergens": ["dairy"],
                                    "budget": 250,
                                },
                                {
                                    "participant_id": "B",
                                    "meal_type": "dinner",
                                    "spice_max": 2,
                                    "budget": 250,
                                },
                            ],
                            "budget": 500,
                            "max_eta_minutes": 60,
                            "split_mode": "equal",
                        }
                    },
                )
                assert group["status"] == "READY", group["message"]
                assert group["total_paise"] <= 50000
                assert group["eta_minutes"] <= 60
                assert len(group["allocations"]) == 2
                assert (
                    sum(row["share_paise"] for row in group["allocations"]) == group["total_paise"]
                )
                assert all(
                    not {"dairy", "peanut"}.intersection(row["dish"]["allergens"])
                    and row["dish"]["veg_type"] == "veg"
                    and row["share_paise"] <= 25000
                    for row in group["allocations"]
                )
                assert group["allocations"][0]["dish"]["spice_level"] >= 4
                assert group["allocations"][1]["dish"]["spice_level"] <= 2
                assert not (await call(legacy, "view_cart"))["items"]
                group_args = {"group_plan_token": group["group_plan_token"]}
                foreign = await modern.call_tool("apply_group_order", group_args)
                assert foreign.is_error
                staged = await call(legacy, "apply_group_order", group_args)
                assert staged["cart"]["total_paise"] == group["total_paise"]
                duplicate = await legacy.call_tool("apply_group_order", group_args)
                assert duplicate.is_error
                group_preview = await call(legacy, "preview_order")
                assert group_preview["cart"]["total_paise"] == group["total_paise"]
                group_order = await call(
                    legacy, "place_order", {"confirmation_id": group_preview["confirmation_id"]}
                )
                assert group_order["total_paise"] == group["total_paise"]
                cancelled = await call(
                    legacy, "cancel_order", {"order_id": group_order["order_id"]}
                )
                assert cancelled["status"] == "CANCELLED"
                print("PASS: Group plan, exact bill split, ownership, atomic staging and checkout")
            print("PASS: Live MCP end-to-end workflow")

    finally:
        cleanup_test_users(tokens)


def run_live_verification(verify):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(socket.SOMAXCONN)

        port = listener.getsockname()[1]

        server = uvicorn.Server(
            uvicorn.Config(
                "backend.main:app",
                host="127.0.0.1",
                port=port,
                lifespan="on",
                log_level="warning",
                access_log=False,
            )
        )

        thread = Thread(
            target=server.run,
            kwargs={"sockets": [listener]},
            daemon=True,
        )

        thread.start()

        try:
            deadline = time.monotonic() + 20

            while not server.started:
                if not thread.is_alive():
                    raise RuntimeError("Uvicorn startup failed")

                if time.monotonic() >= deadline:
                    raise TimeoutError("Uvicorn startup timed out")

                time.sleep(0.1)

            base_url = f"http://127.0.0.1:{port}"

            print("Live MCP endpoint:", f"{base_url}/mcp")

            asyncio.run(verify(base_url))

        finally:
            server.should_exit = True

            thread.join(timeout=15)

            if thread.is_alive():
                raise RuntimeError("Uvicorn shutdown timed out")


def main():
    run_live_verification(verify_live_server)


if __name__ == "__main__":
    main()
