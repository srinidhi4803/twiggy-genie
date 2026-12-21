import asyncio
import json
import os
import shutil
import socket
from pathlib import Path
from uuid import uuid4

import httpx2
from sqlalchemy import delete

from backend.auth.service import city_location
from backend.db import get_session_factory
from backend.models import User
from scripts.mcp_live_smoke import run_live_verification

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"


def available_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def node_executable():
    isolated = (
        ROOT / "data" / "generated" / "frontend-node" / "node_modules" / "node" / "bin" / "node.exe"
    )

    if isolated.exists():
        return str(isolated)

    node = shutil.which("node")

    if not node:
        raise RuntimeError("Node runtime not found")

    return node


async def wait_for_frontend(origin, process):
    async with httpx2.AsyncClient(timeout=3) as client:
        for _ in range(60):
            if process.returncode is not None:
                raise RuntimeError("Next.js exited during startup")

            try:
                response = await client.get(origin)

                if response.status_code == 200:
                    return

            except httpx2.RequestError:
                pass

            await asyncio.sleep(0.5)

    raise TimeoutError("Next.js startup timed out")


async def signup(client, credentials, origin):
    response = await client.post(
        "/api/session/signup",
        json=credentials,
        headers={"Origin": origin},
    )

    assert response.status_code == 201, response.status_code
    assert response.json() == {"authenticated": True}

    cookie = response.headers["set-cookie"].lower()

    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "domain=" not in cookie
    assert response.headers["cache-control"] == "no-store"

    token = client.cookies.get("twiggy_session")

    assert token
    assert token not in response.text

    return token


async def receive_events(client, path, headers=None):
    events = []

    async with client.stream(
        "GET",
        path,
        headers=headers,
        timeout=30,
    ) as response:
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]
        assert "no-store" in response.headers["cache-control"]

        async for line in response.aiter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    return events


async def verify_gateway(origin, backend_url, emails):
    headers = {"Origin": origin}

    with get_session_factory()() as session:
        city, latitude, longitude = city_location(
            session,
            "Bengaluru",
        )

    profile = {
        "diet": "veg",
        "allergens": ["peanut"],
        "city": city,
        "budget": 300,
        "address_line": "Synthetic integration test address",
        "latitude": latitude,
        "longitude": longitude,
    }

    password = uuid4().hex + "Aa!9"

    credentials = [
        {
            "email": email,
            "password": password,
            "profile": profile,
        }
        for email in emails
    ]

    async with (
        httpx2.AsyncClient(base_url=origin, timeout=20) as first,
        httpx2.AsyncClient(base_url=origin, timeout=20) as second,
        httpx2.AsyncClient(base_url=origin, timeout=20) as anonymous,
        httpx2.AsyncClient(base_url=backend_url, timeout=20) as backend,
    ):
        response = await anonymous.get("/api/session")
        assert response.status_code == 401

        response = await anonymous.get("/api/commerce/cart")
        assert response.status_code == 401

        print("PASS: Anonymous access blocked")

        response = await anonymous.post(
            "/api/session/signup",
            json=credentials[0],
            headers={"Origin": "https://untrusted.example"},
        )

        assert response.status_code == 403

        token_a = await signup(first, credentials[0], origin)
        token_b = await signup(second, credentials[1], origin)

        assert token_a != token_b

        print("PASS: Secure independent signup sessions")

        user_a = await first.get("/api/session")
        user_b = await second.get("/api/session")

        user_a.raise_for_status()
        user_b.raise_for_status()

        assert user_a.json()["email"] == emails[0]
        assert user_b.json()["email"] == emails[1]
        assert user_a.json()["user_id"] != user_b.json()["user_id"]

        print("PASS: Session identity isolation")

        response = await anonymous.get(
            "/api/commerce/cart",
            headers={"Authorization": f"Bearer {token_a}"},
        )

        assert response.status_code == 401

        print("PASS: Browser-supplied bearer ignored")

        for bad_headers in (
            {"Origin": "https://untrusted.example"},
            {},
        ):
            response = await first.post(
                "/api/commerce/genie/conversations",
                headers=bad_headers,
            )

            assert response.status_code == 403

        print("PASS: Cross-origin and missing-origin mutations blocked")

        for path in (
            "eval/token",
            "auth/mcp-token",
            "orders/place",
            "orders/approve-high-value",
        ):
            response = await first.post(
                f"/api/commerce/{path}",
                json={},
                headers=headers,
            )

            assert response.status_code == 404, path

        print("PASS: Sensitive endpoints excluded from browser gateway")

        response = await first.post(
            "/api/commerce/catalogue/search",
            content="x" * 33000,
            headers={
                **headers,
                "Content-Type": "application/json",
            },
        )

        assert response.status_code == 413

        response = await first.post(
            "/api/commerce/catalogue/search",
            content="{invalid-json",
            headers={
                **headers,
                "Content-Type": "application/json",
            },
        )

        assert response.status_code == 400

        print("PASS: Request size and JSON validation")

        response = await first.post(
            "/api/commerce/catalogue/search",
            headers=headers,
            json={
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 300,
                "limit": 3,
                "dishes_per_restaurant": 2,
            },
        )

        response.raise_for_status()

        dishes = [
            dish
            for restaurant in response.json()["restaurants"]
            for dish in restaurant["matching_dishes"]
        ]

        assert dishes

        selected = dishes[0]

        assert selected["veg_type"] == "veg"
        assert "peanut" not in selected["allergens"]
        assert selected["price_paise"] <= 30000

        response = await first.post(
            "/api/commerce/cart/items",
            headers=headers,
            json={
                "dish_id": selected["id"],
                "quantity": 1,
            },
        )

        response.raise_for_status()

        cart_a = (await first.get("/api/commerce/cart")).json()
        cart_b = (await second.get("/api/commerce/cart")).json()

        assert len(cart_a["items"]) == 1
        assert cart_b["items"] == []
        assert cart_a["total_paise"] == selected["price_paise"]

        print("PASS: Real catalogue search and cart isolation")

        created = await first.post(
            "/api/commerce/genie/conversations",
            headers=headers,
        )

        assert created.status_code == 201

        conversation_id = created.json()["id"]
        base = f"/api/commerce/genie/conversations/{conversation_id}"

        foreign = await second.get(base)
        assert foreign.status_code == 404

        print("PASS: Conversation ownership enforced")

        # A confirmation without a pending preview is handled
        # deterministically by the backend, without calling an LLM.
        body = {
            "client_request_id": str(uuid4()),
            "message": "yes",
        }

        submitted = await first.post(
            base + "/turns",
            headers=headers,
            json=body,
        )

        assert submitted.status_code == 202

        turn_id = submitted.json()["turn_id"]
        stream_path = f"{base}/turns/{turn_id}/events"

        events = await receive_events(first, stream_path)

        assert events
        assert events[-1]["event_type"] == "turn_completed"

        sequences = [event["sequence"] for event in events]

        assert sequences == sorted(set(sequences))
        assert any(event["event_type"] == "clarification_requested" for event in events)
        assert not any(event["event_type"] == "order_placed" for event in events)

        print("PASS: SSE events forwarded through Next.js")

        turn = await first.get(f"{base}/turns/{turn_id}")

        turn.raise_for_status()

        assert turn.json()["model_provider"] is None

        print("PASS: No model quota consumed")

        repeated = await first.post(
            base + "/turns",
            headers=headers,
            json=body,
        )

        assert repeated.status_code == 202
        assert repeated.json()["turn_id"] == turn_id
        assert repeated.json()["replayed"] is True

        resumed = await receive_events(
            first,
            stream_path,
            headers={"Last-Event-ID": str(sequences[-1])},
        )

        assert resumed == []

        response = await first.get(stream_path + "?after_sequence=-1")

        assert response.status_code == 400

        foreign = await second.get(stream_path)
        assert foreign.status_code == 404

        print("PASS: SSE replay, cursor validation and isolation")

        response = await first.delete(
            "/api/session",
            headers=headers,
        )

        assert response.status_code == 200
        assert response.json() == {"authenticated": False}
        assert not first.cookies.get("twiggy_session")

        response = await first.get("/api/session")
        assert response.status_code == 401

        revoked = await backend.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token_a}"},
        )

        assert revoked.status_code == 401

        assert (await second.get("/api/session")).status_code == 200

        print("PASS: Logout revokes only the intended session")

        invalid = await first.post(
            "/api/session",
            headers=headers,
            json={
                "email": emails[0],
                "password": "incorrect-password",
            },
        )

        assert invalid.status_code == 401

        login = await first.post(
            "/api/session",
            headers=headers,
            json={
                "email": emails[0],
                "password": password,
            },
        )

        assert login.status_code == 200
        assert login.json() == {"authenticated": True}
        assert first.cookies.get("twiggy_session") != token_a

        assert (await first.get("/api/session")).status_code == 200

        print("PASS: Login creates a fresh authenticated session")


async def verify_frontend(backend_url):
    port = available_port()
    origin = f"http://127.0.0.1:{port}"

    emails = [f"gateway-smoke-{uuid4().hex}@example.com" for _ in range(2)]

    env = os.environ.copy()
    env.update(
        {
            "BACKEND_URL": backend_url,
            "APP_ORIGIN": origin,
            "NEXT_TELEMETRY_DISABLED": "1",
        }
    )

    log_path = ROOT / "data" / "generated" / "frontend-smoke.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    with log_path.open("w", encoding="utf-8") as log:
        process = await asyncio.create_subprocess_exec(
            *[
                node_executable(),
                str(FRONTEND / "node_modules" / "next" / "dist" / "bin" / "next"),
                "start",
                "--hostname",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=FRONTEND,
            env=env,
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
        )

        try:
            await wait_for_frontend(origin, process)

            print("PASS: Next.js production server started")
            print("Frontend:", origin)
            print("Backend:", backend_url)

            await verify_gateway(origin, backend_url, emails)

        finally:
            if process.returncode is None:
                process.terminate()

            try:
                await asyncio.wait_for(process.wait(), timeout=10)

            except TimeoutError:
                process.kill()
                await process.wait()

            with get_session_factory().begin() as session:
                session.execute(delete(User).where(User.email.in_(emails)))

            print("PASS: Temporary server and test accounts cleaned up")

    print("PASS: Complete frontend gateway integration verification")


if __name__ == "__main__":
    run_live_verification(verify_frontend)
