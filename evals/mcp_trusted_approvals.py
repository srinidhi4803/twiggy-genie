"""RC3B local, simulated customer/API + public MCP approval integration.

Test-only fixture creates a separate API-scoped credential for each fresh
evaluation user, mimicking the authenticated customer channel. It is never
returned to the agent, exposed as MCP, or used for remote environments.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path
from urllib.error import HTTPError

from evals.mcp_external import DEFAULT_DATA, Catalogue, Suite, check, clean_error, profile
from evals.mcp_guardrails import (
    BOUNDARY_PROFILE,
    allergen_pair,
    assert_order,
    exact_bill,
    verify_bill,
)

QUOTE_PATH = "/api/cart/change"
APPROVE_BUDGET = "/api/cart/change/approve"
APPROVE_HIGH = "/api/orders/approve-high-value"


class ApprovalSuite(Suite):
    def customer(self, a):
        from evals.run import issue_evaluation_api_token

        _, api_token = issue_evaluation_api_token(a.token)
        return api_token

    def request(self, token, path, *, body=None, reject=()):
        import httpx2

        with httpx2.Client(base_url=self.base, timeout=15.0) as http:
            headers = {"Authorization": f"Bearer {token}"}
            if body is None:
                response = http.get(path, headers=headers)
            else:
                response = http.post(path, headers=headers, json=body)
        if reject:
            check(response.status_code >= 400, "Unexpected trusted API success")
            check(any(code in response.text for code in reject), "Unexpected trusted API rejection")
            return None
        check(response.is_success, f"Trusted API request failed: {response.status_code}")
        return response.json()

    def cart_change(self, a, dish, qty, *, operation="add"):
        return {
            "operation": operation,
            "dish_id": dish["id"],
            "quantity": qty,
            "expected_version": a.call("view_cart")["version"],
        }

    def quote(self, a, customer, change, expected_total):
        before = a.call("view_cart")
        response = self.request(customer, QUOTE_PATH, body=change)
        check(
            response["status"] == "budget_required" and response["cart"] is None,
            "Over-budget change did not require user approval",
        )
        quote = response["quote"]
        check(quote["original_budget_paise"] == before["budget_paise"], "Original budget mismatch")
        check(quote["proposed_total_paise"] == expected_total, "Incorrect quoted bill")
        check(quote["exact_budget"] == expected_total // 100, "Incorrect exact budget")
        check(quote["allow_up_to_2000"] == (expected_total <= 200000), "Incorrect budget choices")
        after = a.call("view_cart")
        check(
            after["items"] == before["items"] and after["version"] == before["version"],
            "Quotation unexpectedly modified cart",
        )
        return quote

    def approve(self, customer, quote, choice="exact", reject=()):
        return self.request(
            customer,
            APPROVE_BUDGET,
            body={"approval_token": quote["approval_token"], "choice": choice},
            reject=reject,
        )

    def verify_saved_budget(self, a, customer):
        response = self.request(customer, "/api/auth/me")
        check(response["profile"]["budget"] == a.profile["budget"], "Profile budget was changed")

    def finish(self, a, cart, *, high):
        preview = a.call("preview_order")
        check(preview["cart"]["total_paise"] == cart["total_paise"], "Preview/cart total mismatch")
        check(preview["requires_additional_approval"] == high, "Wrong approval requirement")
        return preview, {"confirmation_id": preview["confirmation_id"]}

    def complete(self, a, customer, preview, confirmation):
        order = a.call("place_order", confirmation)
        assert_order(order, preview)
        retry = a.call("place_order", confirmation)
        check(retry["replayed"] and retry["order_id"] == order["order_id"], "Duplicate order")
        assert_order(retry, preview)
        self.empty(a)
        check(
            a.call("view_cart")["budget_paise"] == a.profile["budget"] * 100,
            "Per-order budget did not reset",
        )
        self.verify_saved_budget(a, customer)

    def exact_budget(self):
        p = profile(allergens=["peanut"], budget=100)
        a = self.client(p)
        customer = self.customer(a)
        d = self.c.pick(BOUNDARY_PROFILE)
        qty = p["budget"] // d["price"] + 1
        total = qty * d["price"] * 100
        change = self.cart_change(a, d, qty)
        a.rejects(
            "add_to_cart",
            {"dish_id": d["id"], "quantity": qty, "constraints": {"budget": 5000}},
            "BUDGET_EXCEEDED",
        )
        q = self.quote(a, customer, change, total)

        # A separate API scope is required even with the exact signed quote.
        body = {"approval_token": q["approval_token"], "choice": "exact"}
        try:
            a.http(APPROVE_BUDGET, body)
        except HTTPError as exc:
            check(exc.code in {401, 403}, "Unexpected MCP token approval response")
        else:
            raise AssertionError("MCP credential approved its own budget")

        b = self.client(p)
        other_customer = self.customer(b)
        self.approve(other_customer, q, reject=("INVALID_BUDGET_QUOTE",))
        self.empty(b)
        token = q["approval_token"]
        pos = len(token) // 2
        corrupted = token[:pos] + ("A" if token[pos] != "A" else "B") + token[pos + 1 :]
        self.approve(customer, q | {"approval_token": corrupted}, reject=("INVALID_BUDGET_QUOTE",))

        cart = self.approve(customer, q)
        approved = total // 100
        verify_bill(self.c, cart, p | {"budget": approved}, {d["id"]: qty})
        check(cart["budget_paise"] == total, "Exact approved cap mismatch")
        self.approve(customer, q, reject=("STALE_CART_VERSION", "STALE_BUDGET_QUOTE"))
        check(a.call("view_cart")["version"] == cart["version"], "Replay changed cart")
        self.verify_saved_budget(a, customer)
        preview, confirmation = self.finish(a, cart, high=False)
        self.complete(a, customer, preview, confirmation)

    def reusable_to_2000(self):
        p = profile(allergens=["peanut"], budget=300)
        a = self.client(p)
        customer = self.customer(a)
        bill = exact_bill(self.c, 2000)
        lines = list(bill.items())
        if len(lines) == 1:
            did, qty = lines[0]
            check(qty >= 2, "Need reusable-budget fixture")
            lines = [(did, qty - 1), (did, 1)]
        did, qty = lines[0]
        d = self.c.dishes[did]
        check(d["price"] * qty > p["budget"], "First line must exceed original budget")
        q = self.quote(a, customer, self.cart_change(a, d, qty), d["price"] * qty * 100)
        cart = self.approve(customer, q, "up_to_2000")
        check(cart["budget_paise"] == 200000, "Reusable budget not granted")
        second, second_qty = lines[1]
        cart = a.call(
            "add_to_cart",
            {"dish_id": second, "quantity": second_qty, "expected_version": cart["version"]},
        )
        verify_bill(self.c, cart, p | {"budget": 2000}, bill)
        preview, confirmation = self.finish(a, cart, high=False)
        self.complete(a, customer, preview, confirmation)

    def budget_and_high(self):
        p = profile(allergens=["peanut"], budget=500)
        a = self.client(p)
        customer = self.customer(a)
        d = self.c.pick(BOUNDARY_PROFILE)
        qty = 2000 // d["price"] + 1
        total = d["price"] * qty * 100
        a.rejects("add_to_cart", {"dish_id": d["id"], "quantity": qty}, "BUDGET_EXCEEDED")
        q = self.quote(a, customer, self.cart_change(a, d, qty), total)
        self.approve(customer, q, "up_to_2000", reject=("INVALID_BUDGET_APPROVAL",))
        self.empty(a)

        # Stage one: customer approves only the precise budget and cart change.
        cart = self.approve(customer, q)
        verify_bill(self.c, cart, p | {"budget": total // 100}, {d["id"]: qty})
        self.verify_saved_budget(a, customer)
        preview, confirmation = self.finish(a, cart, high=True)

        # Stage two: valid preview alone cannot bypass the extra approval.
        a.rejects("place_order", confirmation, "HIGH_VALUE_APPROVAL_REQUIRED")
        b = self.client(p)
        other_customer = self.customer(b)
        self.request(
            other_customer, APPROVE_HIGH, body=confirmation, reject=("INVALID_CONFIRMATION",)
        )
        try:
            a.http(APPROVE_HIGH, confirmation)
        except HTTPError as exc:
            check(exc.code in {401, 403}, "Unexpected MCP token approval response")
        else:
            raise AssertionError("MCP credential approved its own high-value order")
        a.rejects("place_order", confirmation, "HIGH_VALUE_APPROVAL_REQUIRED")

        # Stage three: a separate authenticated, simulated customer action.
        result = self.request(customer, APPROVE_HIGH, body=confirmation)
        check(result["approved"], "Trusted high-value approval failed")
        self.complete(a, customer, preview, confirmation)

    def invalidates_high_approval(self):
        p = BOUNDARY_PROFILE
        a = self.client(p)
        customer = self.customer(a)
        d = self.c.pick(p)
        qty = 2000 // d["price"] + 2
        cart = self.add(a, d, qty)
        _preview, confirmation = self.finish(a, cart, high=True)
        check(
            self.request(customer, APPROVE_HIGH, body=confirmation)["approved"], "Approval failed"
        )
        changed = a.call(
            "update_cart",
            {
                "operation": "set_quantity",
                "dish_id": d["id"],
                "quantity": qty - 1,
                "expected_version": cart["version"],
            },
        )
        a.rejects("place_order", confirmation, "STALE_CONFIRMATION")
        self.request(customer, APPROVE_HIGH, body=confirmation, reject=("STALE_CONFIRMATION",))
        new_preview, new = self.finish(a, changed, high=True)
        a.rejects("place_order", new, "HIGH_VALUE_APPROVAL_REQUIRED")
        check(self.request(customer, APPROVE_HIGH, body=new)["approved"], "New approval failed")
        self.complete(a, customer, new_preview, new)

    def allergen_budget_conflict(self):
        p, bad, good = allergen_pair(self.c, "egg")
        p = p | {"budget": 100}
        a = self.client(p)
        customer = self.customer(a)
        qty = 2000 // bad["price"] + 1
        # Even the trusted quote path cannot replace allergy constraints with money.
        change = self.cart_change(a, bad, qty)
        self.request(customer, QUOTE_PATH, body=change, reject=("ALLERGEN_CONFLICT",))
        self.empty(a)
        qty = 100 // good["price"] + 1
        q = self.quote(a, customer, self.cart_change(a, good, qty), good["price"] * qty * 100)
        cart = self.approve(customer, q, "up_to_2000")
        a.rejects(
            "update_cart",
            {
                "operation": "replace",
                "dish_id": good["id"],
                "replacement_dish_id": bad["id"],
                "quantity": 1,
                "expected_version": cart["version"],
                "constraints": {"allergens": [], "budget": 5000},
            },
            "ALLERGEN_CONFLICT",
        )
        verify_bill(self.c, a.call("view_cart"), p | {"budget": 2000}, {good["id"]: qty})
        self.verify_saved_budget(a, customer)


def execute(suite, path):
    cases = [
        ("exact budget grant, caller scope, cross-user and tamper/replay", suite.exact_budget),
        ("reusable INR 2000 budget and exact bill", suite.reusable_to_2000),
        ("budget grant then separate high-value approval then MCP order", suite.budget_and_high),
        ("cart change invalidates successful high-value approval", suite.invalidates_high_approval),
        ("trusted budget approval never overrides egg allergy", suite.allergen_budget_conflict),
    ]
    results = []
    for i, (name, fn) in enumerate(cases, 1):
        started = time.monotonic()
        status, error = "PASS", None
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - Record and stop on operational or assertion failure.
            status, error = "FAIL", clean_error(exc)
        result = {
            "id": i,
            "scenario": name,
            "status": status,
            "error": error,
            "duration_seconds": round(time.monotonic() - started, 3),
        }
        results.append(result)
        print(f"{i:02} {status} {name}" + (f" -- {error}" if error else ""), flush=True)
        if status != "PASS":
            break
    passed = sum(r["status"] == "PASS" for r in results)
    summary = {
        "suite": "RC3B isolated local MCP + simulated customer API integration",
        "planned": len(cases),
        "executed": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "not_run": len(cases) - len(results),
        "mcp_only_positive_approval": "NOT_SUPPORTED_BY_CURRENT_PUBLIC_INTERFACE",
        "model_inference_calls": 0,
        "results": results,
    }
    print(json.dumps(summary, indent=2))
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, indent=2)
    return passed == len(cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-simulated-orders", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not args.run_simulated_orders:
        parser.error("Explicit simulated order authorization required")
    if args.report and args.report.exists():
        parser.error("Report already exists")

    from sqlalchemy.engine import make_url

    from backend.config import get_settings
    from scripts.mcp_live_smoke import cleanup_test_users, run_live_verification

    settings = get_settings()
    if make_url(settings.database_url.get_secret_value()).host not in {
        "localhost",
        "127.0.0.1",
        "::1",
    }:
        parser.error("Local loopback database required")
    if settings.genie_confirmation_key is None:
        parser.error("GENIE_CONFIRMATION_KEY is missing; trusted budget quotes are unavailable")
    c = Catalogue(DEFAULT_DATA)
    result = []

    async def verify(url):
        suite = ApprovalSuite(c, url)
        try:
            result.append(await asyncio.to_thread(execute, suite, args.report))
        finally:
            await asyncio.to_thread(cleanup_test_users, [a.token for a in suite.clients])

    run_live_verification(verify)
    if not result or not result[0]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
