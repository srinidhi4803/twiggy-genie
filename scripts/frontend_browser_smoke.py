import asyncio
import os
import sys
from uuid import uuid4

from playwright.async_api import async_playwright, expect
from sqlalchemy import delete, select

from backend.config import get_settings
from backend.db import get_session_factory
from backend.models import Order, User
from scripts.frontend_gateway_smoke import (
    FRONTEND,
    ROOT,
    available_port,
    node_executable,
    wait_for_frontend,
)
from scripts.mcp_live_smoke import run_live_verification


async def get_json(page, path):
    response = await page.request.get(path)
    assert response.ok, f"{path}: HTTP {response.status}"
    return await response.json()


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def heading(page, name):
    return page.get_by_role("heading", name=name, exact=True)


async def stop_process(process):
    if process is None:
        return

    if process.returncode is None:
        process.terminate()

    try:
        await asyncio.wait_for(process.wait(), timeout=10)
    except TimeoutError:
        process.kill()
        await process.wait()


def cleanup_user(email):
    with get_session_factory().begin() as session:
        user_ids = session.scalars(select(User.id).where(User.email == email)).all()

        session.execute(delete(Order).where(Order.user_id.in_(user_ids)))

        session.execute(delete(User).where(User.id.in_(user_ids)))


async def customer_journey(page, origin, email, password, screenshots):
    await page.goto(origin)

    await expect(heading(page, "Welcome back")).to_be_visible()

    await page.screenshot(path=str(screenshots / "01-login.png"))

    await button(page, "Create an account").click()

    await page.get_by_label("Email", exact=True).fill(email)
    await page.locator('input[type="password"]').fill(password)

    await page.get_by_label("Delivery city").select_option(label="Bengaluru")

    await page.get_by_placeholder("Demo delivery address").fill("Synthetic browser test address")

    await page.get_by_role(
        "radio",
        name="Vegetarian",
        exact=True,
    ).check()

    await page.get_by_role(
        "checkbox",
        name="peanut",
        exact=True,
    ).check()

    await page.get_by_label("Default order budget (INR)").fill("350")

    await button(page, "Create account").click()

    await expect(heading(page, "Genie")).to_be_visible(timeout=30000)

    composer = page.get_by_role(
        "textbox",
        name="Message Genie",
    )

    await expect(composer).to_be_enabled(timeout=30000)

    user = await get_json(page, "/api/session")

    assert user["email"] == email
    assert user["profile"]["diet"] == "veg"
    assert user["profile"]["allergens"] == ["peanut"]

    cookies = await page.context.cookies()

    cookie = next(item for item in cookies if item["name"] == "twiggy_session")

    assert cookie["httpOnly"]

    assert not await page.evaluate("document.cookie.includes('twiggy_session=')")

    print("PASS: Browser signup and secure session")

    await button(page, "Preferences").click()

    await expect(heading(page, "Your food preferences")).to_be_visible()

    await page.get_by_label("Default order budget (INR)").fill("300")

    await button(page, "Save preferences").click()

    await expect(
        page.get_by_text(
            "Your preferences have been saved.",
            exact=True,
        )
    ).to_be_visible()

    user = await get_json(page, "/api/session")
    assert user["profile"]["budget"] == 300

    await button(page, "Back to Genie").click()

    await expect(composer).to_be_enabled(timeout=30000)

    await page.screenshot(path=str(screenshots / "02-workspace.png"))

    print("PASS: Profile persistence")

    await composer.fill(
        "Find one vegetarian dosa under INR 300, without peanuts, arriving within 30 minutes. Add one eligible dish to my cart. Do not check out yet."
    )

    await button(page, "Send").click()

    print("Waiting for real model and MCP execution")

    await expect(button(page, "Review checkout")).to_be_enabled(timeout=180000)

    cart = await get_json(page, "/api/commerce/cart")

    assert len(cart["items"]) == 1
    item = cart["items"][0]

    assert item["quantity"] == 1
    assert "dosa" in item["name"].lower()
    assert item["veg_type"] == "veg"
    assert not {"peanut", "peanuts"}.intersection(item["allergens"])
    assert cart["total_paise"] < 30000
    assert cart["eta_minutes"] <= 30
    assert cart["checkout_eligible"]

    print("PASS: Real AI-generated cart satisfies all constraints")

    conversations = await get_json(page, "/api/commerce/genie/conversations")

    history_path = "/api/commerce/genie/conversations/" + conversations[0]["id"]

    history = await get_json(page, history_path)
    discovery_turn = history["turns"][-1]

    assert discovery_turn["action"] == "MESSAGE"
    assert discovery_turn["model_provider"] is not None

    print("Discovery turn status:", discovery_turn["status"])

    if discovery_turn["status"] != "COMPLETED":
        assert discovery_turn["status"] == "FAILED"
        assert "AI service is temporarily unavailable" in (
            discovery_turn["assistant_message"] or ""
        )
        print(
            "NOTICE: Provider failed after a verified cart update. "
            "Testing the checkout recovery path."
        )

    await expect(page.get_by_text("No orders yet.", exact=True)).to_be_visible()

    await button(page, "Review checkout").click()

    await expect(button(page, "Confirm order")).to_be_enabled(timeout=30000)

    history = await get_json(page, history_path)
    preview_turn = history["turns"][-1]

    assert preview_turn["action"] == "PREVIEW_CHECKOUT"
    assert preview_turn["status"] == "COMPLETED"
    assert preview_turn["model_provider"] is None
    assert preview_turn["input_tokens"] is None
    assert preview_turn["output_tokens"] is None

    await expect(page.get_by_text("No orders yet.", exact=True)).to_be_visible()

    print("PASS: Checkout preview executed without an LLM call")
    print("PASS: Order still requires explicit confirmation")

    await expect(page.get_by_text("Search restaurants", exact=True)).to_be_visible()

    await expect(page.locator(".cart-item")).to_have_count(1)

    workspace = await get_json(
        page,
        "/api/commerce/genie/workspace",
    )

    cart = await get_json(page, "/api/commerce/cart")

    assert workspace["checkout"] is not None

    assert workspace["checkout"]["status"] == ("AWAITING_CONFIRMATION")

    assert workspace["orders"] == []

    assert "confirmation_id" not in workspace["checkout"]["preview"]

    assert cart["total_paise"] <= 30000
    assert cart["eta_minutes"] <= 30
    assert len(cart["items"]) == 1
    assert cart["items"][0]["veg_type"] == "veg"
    assert "peanut" not in cart["items"][0]["allergens"]

    await page.screenshot(path=str(screenshots / "03-checkout-preview.png"))

    print("PASS: Actual AI tool execution and constrained recommendation")
    print("PASS: No order placed before authorization")
    print("Preview total INR:", cart["total_paise"] / 100)

    await page.reload()

    await expect(button(page, "Confirm order")).to_be_enabled(timeout=30000)

    restored = await get_json(
        page,
        "/api/commerce/genie/workspace",
    )

    assert restored["checkout"]["checkout_id"] == (workspace["checkout"]["checkout_id"])

    print("PASS: Checkout restored after page refresh")

    await button(page, "Confirm order").click()

    await expect(page.locator(".order-summary").first).to_be_visible(timeout=60000)

    await expect(page.locator(".cart-item")).to_have_count(0, timeout=30000)

    completed = await get_json(
        page,
        "/api/commerce/genie/workspace",
    )

    assert len(completed["orders"]) == 1
    assert completed["checkout"] is None

    order = completed["orders"][0]

    assert order["total_paise"] == cart["total_paise"]

    print("PASS: Explicit confirmation placed exactly one order")
    print("Order:", order["order_id"])

    await page.locator(".order-summary").first.click()

    await expect(heading(page, "Order tracking")).to_be_visible()

    await expect(page.locator(".order-summary").first).to_contain_text("delivered", timeout=60000)

    await expect(page.locator(".order-timeline li")).to_have_count(5, timeout=30000)

    tracked = await get_json(
        page,
        f"/api/commerce/orders/{order['order_id']}",
    )

    assert tracked["status"] == "DELIVERED"

    assert [event["status"] for event in tracked["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]

    await page.screenshot(path=str(screenshots / "04-delivered.png"))

    print("PASS: Persistent order worker advanced all five stages")

    await page.set_viewport_size({"width": 390, "height": 844})

    await expect(
        page.get_by_role(
            "navigation",
            name="Workspace panels",
        )
    ).to_be_visible()

    await button(page, "Cart (0)").click()

    await expect(heading(page, "Your cart")).to_be_visible()

    assert await page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    await page.screenshot(path=str(screenshots / "05-mobile-cart.png"))

    print("PASS: Responsive mobile workspace")

    await button(page, "Sign out").click()

    await expect(heading(page, "Welcome back")).to_be_visible()

    await page.get_by_label("Email", exact=True).fill(email)
    await page.locator('input[type="password"]').fill(password)

    await button(page, "Sign in").click()

    await expect(composer).to_be_enabled(timeout=30000)

    restored = await get_json(
        page,
        "/api/commerce/genie/workspace",
    )

    assert restored["orders"][0]["order_id"] == order["order_id"]

    assert await page.locator(".chat-turn").count() >= 2

    print("PASS: Login restores conversation and previous order")


async def verify_browser(backend_url):
    settings = get_settings()
    original_endpoint = settings.genie_mcp_url

    settings.genie_mcp_url = f"{backend_url}/mcp"

    origin = f"http://127.0.0.1:{available_port()}"
    port = origin.rsplit(":", 1)[1]

    email = f"browser-smoke-{uuid4().hex}@example.com"
    password = uuid4().hex + "Aa!9"

    generated = ROOT / "data" / "generated"
    screenshots = generated / "browser-smoke"

    screenshots.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()

    env.update(
        {
            "BACKEND_URL": backend_url,
            "APP_ORIGIN": origin,
            "NEXT_TELEMETRY_DISABLED": "1",
        }
    )

    frontend_process = None
    worker_process = None

    with (
        (generated / "browser-frontend.log").open("w", encoding="utf-8") as frontend_log,
        (generated / "browser-worker.log").open("w", encoding="utf-8") as worker_log,
    ):
        try:
            frontend_process = await asyncio.create_subprocess_exec(
                node_executable(),
                str(FRONTEND / "node_modules" / "next" / "dist" / "bin" / "next"),
                "start",
                "--hostname",
                "127.0.0.1",
                "--port",
                port,
                cwd=FRONTEND,
                env=env,
                stdout=frontend_log,
                stderr=asyncio.subprocess.STDOUT,
            )

            worker_process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "backend.orders.worker",
                "--interval",
                "1",
                cwd=ROOT,
                stdout=worker_log,
                stderr=asyncio.subprocess.STDOUT,
            )

            await wait_for_frontend(origin, frontend_process)

            print("PASS: Temporary frontend and order worker started")
            print("Frontend:", origin)

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    channel="msedge",
                    headless=True,
                )

                context = await browser.new_context(
                    base_url=origin, viewport={"width": 1440, "height": 1000}
                )

                page = await context.new_page()
                errors = []

                page.on(
                    "pageerror",
                    lambda error: errors.append(str(error)),
                )

                passed = False

                try:
                    await customer_journey(
                        page,
                        origin,
                        email,
                        password,
                        screenshots,
                    )

                    assert not errors, errors
                    passed = True

                finally:
                    if not passed:
                        await page.screenshot(path=str(screenshots / "failure.png"))

                    await context.close()
                    await browser.close()

            print("PASS: No uncaught browser JavaScript errors")

        finally:
            await stop_process(frontend_process)
            await stop_process(worker_process)

            settings.genie_mcp_url = original_endpoint

            await asyncio.to_thread(cleanup_user, email)

            print("PASS: Temporary processes and test account cleaned up")

    print("Screenshots:", screenshots)
    print("PASS: COMPLETE REAL BROWSER END-TO-END VERIFICATION")


if __name__ == "__main__":
    run_live_verification(verify_browser)
