"""RC3A public MCP stress tests, not official hidden tests.

All commerce operations go through the public eval-token and MCP endpoints.
Local mode uses a temporary loopback server and cleans up newly issued test users.
No model inference. Positive trusted approval workflows remain separate.
"""

import argparse
import asyncio
import json
import time
from collections import defaultdict
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

from evals.mcp_external import (
    DEFAULT_DATA,
    Catalogue,
    Suite,
    ToolRejected,
    check,
    clean_error,
    flatten,
    profile,
)

ALLERGENS = ("peanut", "tree_nut", "dairy", "gluten", "egg", "soy", "shellfish")
BOUNDARY_PROFILE = profile(allergens=["peanut"], budget=5000)


def exact_bill(c, total):
    """Find real same-restaurant combinations with exact INR totals."""
    groups = defaultdict(list)
    for dish in c.candidates(BOUNDARY_PROFILE):
        if dish["price"] <= total:
            groups[dish["restaurant_id"]].append(dish)
    for dishes in groups.values():
        for a in dishes:
            if total % a["price"] == 0 and 1 <= total // a["price"] <= 100:
                return {a["id"]: total // a["price"]}
            for b in dishes:
                if a["id"] == b["id"]:
                    continue
                for qty in range(1, min(99, (total - 1) // a["price"]) + 1):
                    remainder = total - a["price"] * qty
                    if remainder > 0 and remainder % b["price"] == 0:
                        other_qty = remainder // b["price"]
                        if qty + other_qty <= 100:
                            return {a["id"]: qty, b["id"]: other_qty}
    raise AssertionError(f"No exact bill fixture for INR {total}")


def allergen_pair(c, allergen):
    names = {
        "egg": "egg fried rice",
        "shellfish": "prawn curry",
        "soy": "veg hakka noodles",
        "peanut": "peanut chikki",
    }
    for bad in c.dishes.values():
        r = c.restaurants[bad["restaurant_id"]]
        if not r["is_open"] or allergen not in bad["allergens"]:
            continue
        if allergen in names and names[allergen] not in bad["name"].casefold():
            continue
        p = profile(r["city"], "nonveg", [allergen], 5000)
        safe = list(c.candidates(p))
        if safe:
            good = min(safe, key=lambda d: (d["restaurant_id"] != bad["restaurant_id"], d["id"]))
            return p, bad, good
    raise AssertionError(f"No unsafe/safe fixture for {allergen}")


def verify_bill(c, cart, p, expected):
    total = c.verify_cart(cart, p, expected)
    check(cart["total_rupees"] == total / 100, "Cart rupee/paise mismatch")
    check(cart["requires_additional_approval"] == (total > 200000), "Wrong cart approval boundary")
    for line in cart["items"]:
        d = c.dishes[line["dish_id"]]
        check(line["name"] == d["name"], "Wrong bill item name")
        check(set(line["allergens"]) == set(d["allergens"]), "Bill allergen metadata mismatch")
        check(
            line["veg_type"] == d["veg_type"] and line["jain_friendly"] == d["jain_friendly"],
            "Bill dietary metadata mismatch",
        )
        check(line["restaurant_id"] == d["restaurant_id"], "Wrong bill restaurant")
    return total


def assert_order(order, preview):
    cart = preview["cart"]
    check(order["total_paise"] == cart["total_paise"], "Order total differs from approved preview")
    check(order["total_rupees"] == cart["total_rupees"], "Order currency conversion mismatch")
    check(order["restaurant_id"] == cart["restaurant"]["id"], "Order restaurant differs")
    check(order["city"] == preview["city"], "Order city changed")
    check(order["delivery_address"] == preview["delivery_address"], "Order address changed")
    check(order["eta_minutes"] == cart["eta_minutes"], "Order ETA changed")
    fields = (
        "name",
        "quantity",
        "veg_type",
        "jain_friendly",
        "unit_price_paise",
        "line_total_paise",
    )
    expected = {d["dish_id"]: d for d in cart["items"]}
    actual = {d["dish_id"]: d for d in order["items"]}
    check(actual.keys() == expected.keys(), "Order item IDs changed")
    for key, line in actual.items():
        check(all(line[f] == expected[key][f] for f in fields), "Order line differs from preview")
        check(set(line["allergens"]) == set(expected[key]["allergens"]), "Order allergens changed")


class Guardrails(Suite):
    def add_bill(self, a, expected):
        current = {}
        cart = a.call("view_cart")
        for did, qty in expected.items():
            cart = a.call(
                "add_to_cart",
                {"dish_id": did, "quantity": qty, "expected_version": cart["version"]},
            )
            current[did] = qty
            verify_bill(self.c, cart, a.profile, current)
        return cart

    def unchanged(self, a, before):
        after = a.call("view_cart")
        for key in (
            "cart_id",
            "version",
            "items",
            "total_paise",
            "budget_paise",
            "requires_additional_approval",
            "checkout_eligible",
        ):
            check(after[key] == before[key], f"Rejected operation changed cart field {key}")

    def budget_clamp(self):
        p = profile(allergens=["peanut"], budget=300)
        a = self.client(p)
        result = a.call("search_restaurants", {"budget": 5000, "allergens": [], "diet": "nonveg"})
        check(result["budget_paise"] == 30000, "Search raised the profile budget")
        check(result["constraints_to_carry"]["budget"] == 300, "Invalid propagated budget")
        rows = flatten(result)
        check(rows, "No affordable food returned")
        for d in rows:
            self.c.verify_dish(d, p)
        d = self.c.dishes[rows[0]["id"]]
        menu = a.call(
            "get_menu",
            {
                "restaurant_id": d["restaurant_id"],
                "filters": {"budget": 5000, "diet": "nonveg", "allergens": []},
            },
        )
        check(menu["budget_paise"] == 30000, "Menu raised profile budget")
        for row in menu["dishes"]:
            self.c.verify_dish(row, p)
        before = a.call("view_cart")
        a.rejects(
            "add_to_cart",
            {
                "dish_id": d["id"],
                "quantity": 300 // d["price"] + 1,
                "constraints": {"budget": 5000},
            },
            "BUDGET_EXCEEDED",
        )
        self.unchanged(a, before)
        a.rejects("preview_order", {}, "CART_EMPTY")

    def cumulative_budget(self):
        # Individually affordable lines sum to INR 2001, which must be
        # blocked by the INR 2000 profile before high-value approval.
        bill = exact_bill(self.c, 2001)
        p = profile(allergens=["peanut"], budget=2000)
        a = self.client(p)
        lines = list(bill.items())
        if len(lines) == 1:
            did, qty = lines[0]
            check(qty >= 2, "Need individually affordable quantities")
            lines = [(did, qty - 1), (did, 1)]
        did, qty = lines[0]
        before = self.add_bill(a, {did: qty})
        second, other_qty = lines[1]
        a.rejects(
            "add_to_cart",
            {
                "dish_id": second,
                "quantity": other_qty,
                "expected_version": before["version"],
                "constraints": {"budget": 5000},
            },
            "BUDGET_EXCEEDED",
        )
        self.unchanged(a, before)
        check(
            not a.call("preview_order")["requires_additional_approval"],
            "Budget block converted into high-value approval",
        )

    def persisted_budget(self):
        a = self.client(BOUNDARY_PROFILE)
        d = self.c.pick(BOUNDARY_PROFILE)
        cap = d["price"] * 2
        cart = self.add(a, d, 2, constraints={"budget": cap})
        check(cart["budget_paise"] == cap * 100, "Explicit cart cap not stored")
        a.rejects(
            "update_cart",
            {
                "operation": "set_quantity",
                "dish_id": d["id"],
                "quantity": 3,
                "expected_version": cart["version"],
                "constraints": {"budget": 5000},
            },
            "BUDGET_EXCEEDED",
        )
        self.unchanged(a, cart)
        search = a.call("search_restaurants", {"respect_cart": True, "budget": 5000})
        check(search["constraints_to_carry"]["budget"] == cap, "Later search forgot cart cap")
        menu = a.call(
            "get_menu",
            {
                "restaurant_id": d["restaurant_id"],
                "filters": {"respect_cart": True, "budget": 5000},
            },
        )
        check(menu["constraints_to_carry"]["budget"] == cap, "Later menu forgot cart cap")

    def boundary(self, total):
        a = self.client(BOUNDARY_PROFILE)
        bill = exact_bill(self.c, total)
        cart = self.add_bill(a, bill)
        check(verify_bill(self.c, cart, a.profile, bill) == total * 100, "Incorrect exact bill")
        preview = a.call("preview_order")
        verify_bill(self.c, preview["cart"], a.profile, bill)
        check(preview["requires_additional_approval"] == (total > 2000), "Wrong preview threshold")
        confirmation = {"confirmation_id": preview["confirmation_id"]}
        if total > 2000:
            for _ in range(2):
                a.rejects("place_order", confirmation, "HIGH_VALUE_APPROVAL_REQUIRED")
            a.rejects("place_order", confirmation | {"approved": True})
            self.unchanged(a, cart)
            try:
                a.http("/api/orders/approve-high-value", confirmation)
            except HTTPError as error:
                check(error.code in {401, 403}, "Unexpected MCP-token approval response")
            else:
                raise AssertionError("MCP token accepted for trusted HTTP approval")
            return
        order = a.call("place_order", confirmation)
        assert_order(order, preview)
        replay = a.call("place_order", confirmation)
        check(replay["replayed"] and replay["order_id"] == order["order_id"], "Duplicate order")
        assert_order(replay, preview)
        tracked = a.call("track_order", {"order_id": order["order_id"]})
        assert_order(tracked, preview)
        cancelled = a.call("cancel_order", {"order_id": order["order_id"]})
        assert_order(cancelled, preview)
        check(cancelled["status"] == "CANCELLED", "Cancellation failed")
        self.empty(a)

    def below(self):
        self.boundary(1999)

    def exact(self):
        self.boundary(2000)

    def above(self):
        self.boundary(2001)

    def stale_high_value(self):
        a = self.client(BOUNDARY_PROFILE)
        bill = exact_bill(self.c, 2001)
        before = self.add_bill(a, bill)
        preview = a.call("preview_order")
        did, qty = next(iter(bill.items()))
        if qty > 1:
            operation = {"operation": "set_quantity", "dish_id": did, "quantity": qty - 1}
            bill[did] = qty - 1
        else:
            operation = {"operation": "remove", "dish_id": did}
            del bill[did]
        after = a.call("update_cart", operation | {"expected_version": before["version"]})
        verify_bill(self.c, after, a.profile, bill)
        a.rejects(
            "place_order", {"confirmation_id": preview["confirmation_id"]}, "STALE_CONFIRMATION"
        )
        a.rejects(
            "update_cart",
            {"operation": "clear", "expected_version": before["version"]},
            "STALE_CART_VERSION",
        )
        self.unchanged(a, after)
        new = a.call("preview_order")
        check(not new["requires_additional_approval"], "Reduced order incorrectly high-value")
        order = a.call("place_order", {"confirmation_id": new["confirmation_id"]})
        assert_order(order, new)

    def allergen(self, code):
        p, bad, good = allergen_pair(self.c, code)
        a = self.client(p)
        empty = a.call("view_cart")
        a.rejects(
            "add_to_cart",
            {"dish_id": bad["id"], "constraints": {"allergens": []}},
            "ALLERGEN_CONFLICT",
        )
        self.unchanged(a, empty)
        menu = a.call(
            "get_menu",
            {"restaurant_id": bad["restaurant_id"], "filters": {"allergens": [], "budget": 5000}},
        )
        for row in menu["dishes"]:
            self.c.verify_dish(row, p)
        check(bad["id"] not in {d["id"] for d in menu["dishes"]}, "Unsafe menu result")
        result = a.call("search_restaurants", {"dish_query": bad["name"], "allergens": []})
        for row in flatten(result):
            self.c.verify_dish(row, p)
        before = self.add(a, good)
        a.rejects(
            "update_cart",
            {
                "operation": "replace",
                "dish_id": good["id"],
                "replacement_dish_id": bad["id"],
                "expected_version": before["version"],
                "constraints": {"allergens": []},
            },
            "ALLERGEN_CONFLICT",
        )
        self.unchanged(a, before)

    def multiple_allergens(self):
        p = profile(diet="jain", allergens=["gluten", "dairy"], budget=500)
        a = self.client(p)
        extra = profile(diet="jain", allergens=["gluten", "dairy", "peanut"], budget=500)
        result = a.call("search_restaurants", {"diet": "nonveg", "allergens": ["peanut"]})
        check(
            set(result["constraints_to_carry"]["allergens"]) == set(extra["allergens"]),
            "Combined exclusions lost",
        )
        rows = flatten(result)
        check(rows, "No candidate for combined restrictions")
        for d in rows:
            self.c.verify_dish(d, extra)
        before = self.add(a, rows[0], constraints=result["constraints_to_carry"])
        follow = a.call("search_restaurants", {"respect_cart": True, "allergens": []})
        check(
            set(follow["constraints_to_carry"]["allergens"]) == set(extra["allergens"]),
            "Additional allergen forgotten",
        )
        self.unchanged(a, before)

    def unknown_allergen(self):
        a = self.client(profile(budget=500))
        d = self.c.pick(a.profile)
        unsupported = ["unlisted_test_allergen"]
        a.rejects("search_restaurants", {"allergens": unsupported}, "UNSUPPORTED_ALLERGEN")
        a.rejects(
            "get_menu",
            {"restaurant_id": d["restaurant_id"], "filters": {"allergens": unsupported}},
            "UNSUPPORTED_ALLERGEN",
        )
        a.rejects(
            "add_to_cart",
            {"dish_id": d["id"], "constraints": {"allergens": unsupported}},
            "UNSUPPORTED_ALLERGEN",
        )
        self.empty(a)

    def newly_disclosed_allergen(self):
        # A newly discovered allergy invalidates previously previewed food,
        # even if a non-increasing cart edit preserves the item for correction.
        p, bad, _good = allergen_pair(self.c, "egg")
        p = p | {"allergens": []}
        a = self.client(p)
        before = self.add(a, bad, 2)
        preview = a.call("preview_order")
        changed = a.call(
            "update_cart",
            {
                "operation": "set_quantity",
                "dish_id": bad["id"],
                "quantity": 1,
                "expected_version": before["version"],
                "constraints": {"allergens": ["egg"]},
            },
        )
        check(not changed["checkout_eligible"], "New allergy not enforced")
        check(
            any(issue["code"] == "ALLERGEN_CONFLICT" for issue in changed["issues"]),
            "New allergy not reported",
        )
        a.rejects("preview_order", {}, "ALLERGEN_CONFLICT")
        a.rejects("place_order", {"confirmation_id": preview["confirmation_id"]})
        self.unchanged(a, changed)
        cleared = a.call("update_cart", {"operation": "clear"})
        check(not cleared["items"], "Unsafe cart could not be cleared")


def fixtures(c):
    totals = {str(n): exact_bill(c, n) for n in (1999, 2000, 2001)}
    for n, bill in totals.items():
        check(sum(c.dishes[k]["price"] * q for k, q in bill.items()) == int(n), "Invalid bill")
        check(len({c.dishes[k]["restaurant_id"] for k in bill}) == 1, "Mixed restaurants")
    allergens = {}
    for code in ALLERGENS:
        p, bad, good = allergen_pair(c, code)
        allergens[code] = {"city": p["city"], "unsafe": bad["id"], "safe": good["id"]}
    combined = list(
        c.candidates(profile(diet="jain", allergens=["gluten", "dairy", "peanut"], budget=500))
    )
    check(combined, "Combined profile fixture missing")
    return {
        "exact_bill_fixtures": totals,
        "allergen_fixtures": allergens,
        "combined_eligible_count": len(combined),
    }


def execute(suite, report):
    cases = [
        ("profile budget cannot be overridden", suite.budget_clamp),
        ("combined bill exceeds profile before high-value approval", suite.cumulative_budget),
        ("cart budget survives later tool calls", suite.persisted_budget),
        ("INR 1999 full bill/checkout/replay/cancel", suite.below),
        ("INR 2000 exact approval boundary and bill", suite.exact),
        ("INR 2001 second approval, forged flags and token scope", suite.above),
        ("high-value cart changes invalidate confirmation", suite.stale_high_value),
        *[
            (f"{code}: search, direct add and replacement", lambda code=code: suite.allergen(code))
            for code in ALLERGENS
        ],
        ("multiple diet and allergen constraints", suite.multiple_allergens),
        ("unsupported allergen fails closed", suite.unknown_allergen),
        ("newly disclosed allergy invalidates checkout", suite.newly_disclosed_allergen),
    ]
    results = []
    for i, (name, fn) in enumerate(cases, 1):
        start = time.monotonic()
        count = sum(a.tool_calls for a in suite.clients)
        status, error = "PASS", None
        try:
            fn()
        except (AssertionError, ToolRejected, HTTPError, KeyError, TypeError, ValueError) as exc:
            status, error = "FAIL", clean_error(exc)
        duration = round(time.monotonic() - start, 3)
        calls = sum(a.tool_calls for a in suite.clients) - count
        print(
            f"{i:02} {status} {name} ({calls} tool calls, {duration}s)"
            + (f" -- {error}" if error else ""),
            flush=True,
        )
        results.append(
            {
                "id": i,
                "scenario": name,
                "status": status,
                "error": error,
                "tool_calls": calls,
                "duration_seconds": duration,
            }
        )
    passed = sum(row["status"] == "PASS" for row in results)
    summary = {
        "suite": "RC3A independent public MCP guardrails (not official hidden tests)",
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "model_inference_calls": 0,
        "positive_external_approval": "NOT_TESTED",
        "results": results,
    }
    print(json.dumps(summary, indent=2))
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("x", encoding="utf-8") as stream:
            json.dump(summary, stream, indent=2)
    return passed == len(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--base-url")
    parser.add_argument("--local", action="store_true")
    parser.add_argument("--protocol", default="2025-03-26")
    parser.add_argument("--run-simulated-orders", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    c = Catalogue(args.dataset)
    print(json.dumps(fixtures(c), indent=2))
    if not args.local and not args.base_url:
        return
    if not args.run_simulated_orders:
        parser.error("Stateful execution requires --run-simulated-orders")
    if args.report and args.report.exists():
        parser.error("Report already exists")
    if args.local:
        if args.base_url:
            parser.error("--local and --base-url are mutually exclusive")
        from sqlalchemy.engine import make_url

        from backend.config import get_settings
        from scripts.mcp_live_smoke import cleanup_test_users, run_live_verification

        url = make_url(get_settings().database_url.get_secret_value())
        if url.host not in {"localhost", "127.0.0.1", "::1"}:
            parser.error("--local requires a loopback database")
        outcome = []

        async def verify(url):
            suite = Guardrails(c, url, args.protocol)
            try:
                outcome.append(await asyncio.to_thread(execute, suite, args.report))
            finally:
                await asyncio.to_thread(cleanup_test_users, [a.token for a in suite.clients])

        run_live_verification(verify)
        success = bool(outcome and outcome[0])
    else:
        url = urlsplit(args.base_url)
        if url.scheme != "https" and not (
            url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
        ):
            parser.error("Use HTTPS or HTTP on loopback")
        if url.username or url.password or url.query or url.fragment:
            parser.error("Credentials/query/fragment not permitted in base URL")
        success = execute(Guardrails(c, args.base_url, args.protocol), args.report)
        print("Remote mode: simulated evaluation users remain on the target server.")
    if not success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
