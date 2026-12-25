import asyncio
import json
import os
import subprocess
import tempfile
from pathlib import Path

import httpx2

from scripts.mcp_live_smoke import (
    cleanup_test_users,
    expected_tools,
    issue_test_token,
    run_live_verification,
)

RUNTIME = Path("data/generated/mcp-inspector").resolve()


def inspector_call(endpoint, token, method, *arguments):
    node = RUNTIME / "node_modules/node/bin/node.exe"

    package = RUNTIME / "node_modules/@modelcontextprotocol/inspector"

    metadata = json.loads((package / "package.json").read_text(encoding="utf-8"))

    binary = metadata["bin"]

    entrypoint = package / (binary["mcp-inspector"] if isinstance(binary, dict) else binary)

    assert metadata["version"] == "2.20.0"
    assert node.is_file()
    assert entrypoint.is_file()

    with tempfile.TemporaryDirectory(prefix="twiggy-inspector-") as directory:
        folder = Path(directory)

        config = folder / "mcp.json"

        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "twiggy": {
                            "type": "http",
                            "url": endpoint,
                            "headers": {"Authorization": f"Bearer {token}"},
                        }
                    }
                }
            ),
            encoding="utf-8",
        )

        env = os.environ.copy()

        env["PATH"] = str(node.parent) + os.pathsep + env.get("PATH", "")

        env["MCP_STORAGE_DIR"] = str(folder / "storage")
        env["MCP_INSPECTOR_OAUTH_STATE_PATH"] = str(folder / "oauth.json")

        result = subprocess.run(
            [
                str(node),
                str(entrypoint),
                "--cli",
                "--config",
                str(config),
                "--server",
                "twiggy",
                "--method",
                method,
                "--format",
                "json",
                *arguments,
            ],
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )

        if result.returncode != 0:
            diagnostic = result.stderr.replace(token, "[REDACTED]")

            raise RuntimeError(f"Inspector failed ({result.returncode}): {diagnostic[-2000:]}")

        payload = json.loads(result.stdout)

        return payload["result"]


async def verify_inspector(base_url):
    tokens = []

    try:
        async with httpx2.AsyncClient(
            base_url=base_url,
            timeout=15.0,
        ) as http_client:
            token = await issue_test_token(
                http_client,
                tokens,
                300,
            )

        endpoint = f"{base_url}/mcp"

        discover = await asyncio.to_thread(
            inspector_call,
            endpoint,
            token,
            "tools/list",
        )

        names = {tool["name"] for tool in discover["tools"]}

        assert names == expected_tools()

        print(f"PASS: Official MCP Inspector discovered all {len(names)} enabled tools")
        print("Tools:", ", ".join(sorted(names)))

        cart_result = await asyncio.to_thread(
            inspector_call,
            endpoint,
            token,
            "tools/call",
            "--tool-name",
            "view_cart",
        )

        assert not cart_result.get("isError", False)

        cart = cart_result["structuredContent"]

        assert cart["budget_paise"] == 30000
        assert cart["items"] == []

        print("PASS: MCP Inspector retrieved authenticated cart")

        search_result = await asyncio.to_thread(
            inspector_call,
            endpoint,
            token,
            "tools/call",
            "--tool-name",
            "search_restaurants",
            "--tool-args-json",
            json.dumps(
                {
                    "query": "Mysore Masala Dosa",
                    "diet": "veg",
                    "allergens": ["peanut"],
                    "budget": 300,
                    "max_eta_minutes": 30,
                }
            ),
        )

        assert not search_result.get("isError", False)

        result = search_result["structuredContent"]

        dishes = [
            dish for restaurant in result["restaurants"] for dish in restaurant["matching_dishes"]
        ]

        assert dishes

        assert any(dish["id"] == "D2114" for dish in dishes)

        for dish in dishes:
            assert dish["veg_type"] == "veg"
            assert "peanut" not in dish["allergens"]
            assert dish["price_paise"] <= 30000
            assert dish["eta_minutes"] <= 30

            print(
                dish["id"],
                dish["name"],
                "INR",
                dish["price_rupees"],
                "ETA:",
                dish["eta_minutes"],
            )

        print("PASS: Actual catalogue search through MCP Inspector")
        print("PASS: Independent real-client MCP compatibility")

    finally:
        cleanup_test_users(tokens)


if __name__ == "__main__":
    run_live_verification(verify_inspector)
