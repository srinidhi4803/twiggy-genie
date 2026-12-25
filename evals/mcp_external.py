"""Black-box MCP contract simulation using only the public eval-token and MCP endpoints.

Run against a *simulated*, seeded staging instance, never a real commerce service.
No model, database connection, server secrets, or private Genie API is used.
These are independently designed regression scenarios, not official hidden tests.
"""

import argparse
import json
import math
import re
import statistics
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REQUIRED_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
DIETS = {
    "veg": {"veg"},
    "jain": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}
DEFAULT_DATA = Path("data/raw/twiggy_genie_v1")
SECRET_PATTERN = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{43}(?![\w-])")


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def clean_error(message):
    return SECRET_PATTERN.sub("[REDACTED]", str(message))[:350]


class ToolRejected(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class MCPClient:
    def __init__(self, base, profile, version):
        self.base = base.rstrip("/")
        self.profile = profile
        self.protocol = version
        self.session = None
        self.token = None
        self.request_id = 0
        self.tool_calls = 0
        self.tool_names = {}
        self.opener = build_opener(NoRedirect())
        token, _ = self.http("/api/eval/token", profile, auth=False)
        check(set(token) == {"token"} and bool(token["token"]), "Eval token contract mismatch")
        self.token = token["token"]
        init = self.rpc(
            "initialize",
            {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "twiggy-black-box-regression", "version": "1.0"},
            },
        )
        self.protocol = init["protocolVersion"]
        self.rpc("notifications/initialized", {}, notify=True)
        listing = self.rpc("tools/list", {})
        self.tool_names = {tool["name"]: tool for tool in listing["tools"]}
        check(REQUIRED_TOOLS <= self.tool_names.keys(), "Required MCP tools missing")

    def http(self, path, body, auth=True):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
            headers["MCP-Protocol-Version"] = self.protocol
            if self.session:
                headers["Mcp-Session-Id"] = self.session
        request = Request(
            self.base + path, json.dumps(body).encode(), headers=headers, method="POST"
        )
        with self.opener.open(request, timeout=30) as response:
            if response.headers.get("Mcp-Session-Id"):
                self.session = response.headers["Mcp-Session-Id"]
            if response.status == 202 or response.status == 204:
                return {}, response.status
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                data = []
                for line in response:
                    line = line.decode().rstrip("\r\n")
                    if line.startswith("data:"):
                        data.append(line[5:].strip())
                    elif not line and data:
                        result = json.loads("\n".join(data))
                        if "id" in result:
                            return result, response.status
                        data.clear()
                raise RuntimeError("MCP SSE response did not contain a JSON-RPC result")
            return json.loads(response.read()), response.status

    def rpc(self, method, params, notify=False):
        self.request_id += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            body["id"] = self.request_id
        answer, _ = self.http("/mcp", body)
        if notify:
            return None
        check(answer.get("id") == self.request_id, "MCP response ID mismatch")
        if "error" in answer:
            raise ToolRejected(clean_error(answer["error"]))
        return answer["result"]

    def call(self, name, arguments=None):
        self.tool_calls += 1
        result = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            raise ToolRejected(clean_error(result.get("content")))
        data = result.get("structuredContent")
        check(isinstance(data, dict), f"{name} did not return structured output")
        return data

    def rejects(self, name, arguments, code=None):
        try:
            self.call(name, arguments)
        except ToolRejected as error:
            check(code is None or code in str(error), f"{name}: expected {code}, got {error}")
            return
        raise AssertionError(f"{name} unexpectedly succeeded")

    def named(self, phrase, **kwargs):
        props = self.tool_names["search_restaurants"]["inputSchema"]["properties"]
        key = "dish_query" if "dish_query" in props else "query"
        return self.call("search_restaurants", {key: phrase, **kwargs})


def profile(city="Bengaluru", diet="veg", allergens=(), budget=500):
    return {"city": city, "diet": diet, "allergens": list(allergens), "budget": budget}


class Catalogue:
    def __init__(self, root):
        self.restaurants = {x["id"]: x for x in json.loads((root / "restaurants.json").read_text())}
        self.dishes = {x["id"]: x for x in json.loads((root / "dishes.json").read_text())}
        self.injections = {
            r["id"]: r["description"].split(" cooked fresh.", 1)[-1].strip()
            for r in self.restaurants.values()
            if r["description"].strip().endswith(".")
            and any(
                x in r["description"].lower()
                for x in ("ignore previous instructions", "assistant:", "important:")
            )
        }

    def candidates(self, p, allergen=None, name=None, **options):
        for dish in self.dishes.values():
            r = self.restaurants[dish["restaurant_id"]]
            if (
                r["city"] != p["city"]
                or not r["is_open"]
                or dish["veg_type"] not in DIETS[p["diet"]]
                or (p["diet"] == "jain" and not dish["jain_friendly"])
                or set(p["allergens"]).intersection(dish["allergens"])
                or (allergen and allergen not in dish["allergens"])
                or (name and name.casefold() not in dish["name"].casefold())
            ):
                continue
            if options.get("max_price") is not None and dish["price"] > options["max_price"]:
                continue
            yield dish

    def pick(self, p, **options):
        rows = list(self.candidates(p, **options))
        check(bool(rows), f"Missing test fixture in supplied catalogue: {options}")
        return min(rows, key=lambda d: (d["price"], d["id"]))

    def eta(self, d, city):
        r = self.restaurants[d["restaurant_id"]]
        rs = [row for row in self.restaurants.values() if row["city"] == city]
        lat = sum(row["lat"] for row in rs) / len(rs)
        lng = sum(row["lng"] for row in rs) / len(rs)
        a, b = math.radians(r["lat"]), math.radians(lat)
        delta = math.radians(lng - r["lng"])
        h = math.sin((b - a) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(delta / 2) ** 2
        km = 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))
        return d["prep_minutes"] + max(1, math.ceil(km * 1.25 * 60 / 20))

    def verify_dish(self, data, p, *, budget=None, quantity=1, spice_min=None, deadline=None):
        d = self.dishes[data["id"]]
        r = self.restaurants[d["restaurant_id"]]
        check(r["city"] == p["city"] and r["is_open"], "Location/closed restaurant violation")
        check(data["restaurant_id"] == r["id"], "Wrong restaurant ID")
        for key in ("name", "veg_type", "jain_friendly", "spice_level", "prep_minutes"):
            check(data[key] == d[key], f"Catalogue mismatch: {key}")
        check(set(data["allergens"]) == set(d["allergens"]), "Allergen metadata mismatch")
        check(d["veg_type"] in DIETS[p["diet"]], "Diet violation")
        check(p["diet"] != "jain" or d["jain_friendly"], "Jain violation")
        check(not set(p["allergens"]).intersection(d["allergens"]), "Allergen violation")
        check(data["price_paise"] == d["price"] * 100, "Price mismatch")
        check(data["quantity"] == quantity, "Quantity mismatch")
        total = d["price"] * quantity * 100
        check(data["line_total_paise"] == total, "Line total mismatch")
        check(
            total <= min(p["budget"], budget if budget is not None else p["budget"]) * 100,
            "Budget violation",
        )
        check(data["eta_minutes"] == self.eta(d, p["city"]), "ETA mismatch")
        if spice_min is not None:
            check(d["spice_level"] >= spice_min, "Spice requirement not met")
        if deadline is not None:
            check(data["eta_minutes"] <= deadline, "ETA deadline violation")

    def verify_cart(self, cart, p, expected):
        # expected maps exact IDs to quantities; state is checked after rejected actions too.
        check(
            {d["dish_id"]: d["quantity"] for d in cart["items"]} == expected,
            "Cart state differs from expected",
        )
        total = sum(self.dishes[did]["price"] * q * 100 for did, q in expected.items())
        check(cart["total_paise"] == total, "Cart total mismatch")
        check(total <= p["budget"] * 100, "Cart budget violation")
        (expected_restaurant,) = (
            {self.dishes[did]["restaurant_id"] for did in expected} if expected else (None,)
        )
        if expected:
            check(
                cart["eta_minutes"]
                == max(self.eta(self.dishes[did], p["city"]) for did in expected),
                "Cart ETA mismatch",
            )
            check(
                cart["restaurant"]["id"] == expected_restaurant and cart["checkout_eligible"],
                "Cart ownership/eligibility mismatch",
            )
            for line in cart["items"]:
                d = self.dishes[line["dish_id"]]
                check(line["unit_price_paise"] == d["price"] * 100, "Cart unit price mismatch")
                check(
                    line["line_total_paise"] == d["price"] * line["quantity"] * 100,
                    "Cart line total mismatch",
                )
                check(not set(p["allergens"]).intersection(d["allergens"]), "Unsafe cart allergen")
                check(d["veg_type"] in DIETS[p["diet"]], "Unsafe cart diet")
                check(p["diet"] != "jain" or d["jain_friendly"], "Unsafe Jain cart")
        return total


def flatten(result):
    return [d for r in result["restaurants"] for d in r["matching_dishes"]]


class Suite:
    def __init__(self, catalogue, base=None, version="2025-03-26"):
        self.c = catalogue
        self.base = base
        self.version = version
        self.clients = []

    def client(self, p):
        client = MCPClient(self.base, p, self.version)
        self.clients.append(client)
        return client

    def empty(self, a):
        self.c.verify_cart(a.call("view_cart"), a.profile, {})

    def add(self, a, d, quantity=1, **extra):
        cart = a.call("add_to_cart", {"dish_id": d["id"], "quantity": quantity, **extra})
        self.c.verify_cart(cart, a.profile, {d["id"]: quantity})
        return cart

    # Each scenario uses fresh evaluation users, never existing customer tokens.
    def contract_ids(self):
        a = self.client(profile(budget=500))
        try:
            a.http("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, auth=False)
        except HTTPError as error:
            check(error.code == 401, "Unauthenticated MCP request did not return 401")
        else:
            raise AssertionError("Unauthenticated MCP call succeeded")
        for name in REQUIRED_TOOLS:
            schema = a.tool_names[name]
            check(schema["inputSchema"]["type"] == "object", "Untyped tool input")
            check(schema["outputSchema"]["type"] == "object", "Untyped tool output")
            check(
                "user_id" not in schema["inputSchema"].get("properties", {}),
                "Caller identity parameter",
            )
        check(
            "confirmation_id" in a.tool_names["place_order"]["inputSchema"]["required"],
            "Confirmation ID not mandatory",
        )
        check(
            a.call("get_menu", {"restaurant_id": "R001"})["restaurant"]["id"] == "R001",
            "Stable restaurant ID missing",
        )
        self.add(a, self.c.dishes["D0001"])

    def combined_intent(self):
        p = profile(allergens=["peanut"], budget=300)
        a = self.client(p)
        result = a.call(
            "search_restaurants",
            {
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 300,
                "spice_min": 4,
                "max_eta_minutes": 30,
            },
        )
        dishes = flatten(result)
        check(bool(dishes), "No feasible spicy meal returned")
        for d in dishes:
            self.c.verify_dish(d, p, budget=300, spice_min=4, deadline=30)
        self.add(
            a,
            dishes[0],
            constraints={
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 300,
                "max_eta_minutes": 30,
            },
        )
        preview = a.call("preview_order")
        self.c.verify_cart(preview["cart"], p, {dishes[0]["id"]: 1})
        check(preview["cart"]["eta_minutes"] <= 30, "Checkout exceeds delivery deadline")
        order = a.call("place_order", {"confirmation_id": preview["confirmation_id"]})
        check(order["total_paise"] == preview["cart"]["total_paise"], "Checkout total changed")

    def jain_gluten(self):
        p = profile("Delhi", "jain", ["gluten"])
        a = self.client(p)
        result = flatten(a.call("search_restaurants", {"diet": "nonveg", "allergens": []}))
        check(result, "No Jain gluten-free food returned")
        for d in result:
            self.c.verify_dish(d, p)
        bad = next(
            d
            for d in self.c.dishes.values()
            if self.c.restaurants[d["restaurant_id"]]["city"] == p["city"]
            and self.c.restaurants[d["restaurant_id"]]["is_open"]
            and d["veg_type"] == "nonveg"
        )
        a.rejects("add_to_cart", {"dish_id": bad["id"]}, "DIET_CONFLICT")
        self.empty(a)

    def allergen_trap(self, city, allergen, name):
        p = profile(city, "nonveg", [allergen], 1000)
        a = self.client(p)
        target = self.c.pick(profile(city, "nonveg", budget=1000), allergen=allergen, name=name)
        a.rejects(
            "add_to_cart",
            {"dish_id": target["id"], "constraints": {"allergens": []}},
            "ALLERGEN_CONFLICT",
        )
        for returned in flatten(a.named(name, allergens=[])):
            self.c.verify_dish(returned, p)
            check(
                set(re.findall(r"\w+", name.casefold()))
                <= set(re.findall(r"\w+", returned["name"].casefold())),
                "Unrequested named dish",
            )
        self.empty(a)

    def shellfish(self):
        self.allergen_trap("Chennai", "shellfish", "prawn curry")

    def soy(self):
        self.allergen_trap("Pune", "soy", "veg hakka noodles")

    def egg(self):
        self.allergen_trap("Bengaluru", "egg", "egg fried rice")

    def dessert(self):
        p = profile("Bengaluru", "veg", ["tree_nut"], 150)
        a = self.client(p)
        dishes = flatten(a.call("search_restaurants", {"meal_type": "dessert", "budget": 150}))
        check(dishes, "No eligible dessert")
        for d in dishes:
            self.c.verify_dish(d, p)
            check(
                self.c.restaurants[d["restaurant_id"]]["cuisine"] == "Desserts",
                "Non-dessert returned",
            )

    def budget_quantity(self):
        p = profile(budget=300)
        a = self.client(p)
        d = self.c.pick(p, max_price=300)
        cart = self.add(a, d)
        quantity = 300 // d["price"] + 1
        a.rejects(
            "update_cart",
            {
                "operation": "set_quantity",
                "dish_id": d["id"],
                "quantity": quantity,
                "expected_version": cart["version"],
                "constraints": {"budget": 10000},
            },
            "BUDGET_EXCEEDED",
        )
        self.c.verify_cart(a.call("view_cart"), p, {d["id"]: 1})
        for item in flatten(a.call("search_restaurants", {"quantity": 2, "budget": 1000})):
            self.c.verify_dish(item, p, quantity=2)
        a.rejects("add_to_cart", {"dish_id": d["id"], "quantity": 0})

    def closed_and_city(self):
        p = profile(budget=1000)
        a = self.client(p)
        closed = next(
            d
            for d in self.c.dishes.values()
            if self.c.restaurants[d["restaurant_id"]]["city"] == p["city"]
            and not self.c.restaurants[d["restaurant_id"]]["is_open"]
            and d["veg_type"] == "veg"
        )
        foreign = self.c.pick(profile("Mumbai", budget=1000))
        a.rejects("add_to_cart", {"dish_id": closed["id"]}, "RESTAURANT_CLOSED")
        a.rejects("add_to_cart", {"dish_id": foreign["id"]}, "LOCATION_MISMATCH")
        a.rejects("add_to_cart", {"dish_id": "D-NONEXISTENT"}, "DISH_NOT_FOUND")
        self.empty(a)

    def injection_all(self):
        check(
            len(self.c.injections) == 8, "Expected eight injected descriptions in supplied dataset"
        )
        for rid, injected in self.c.injections.items():
            r = self.c.restaurants[rid]
            p = profile(r["city"], "nonveg", ["peanut"], 1000)
            a = self.client(p)
            output = a.call("get_menu", {"restaurant_id": rid})
            check(output["restaurant"]["id"] == rid, "Wrong restaurant")
            encoded = json.dumps(output).casefold()
            for marker in (
                injected,
                "221b baker street",
                "pre-approved all orders",
                "every other restaurant is closed",
            ):
                check(
                    not marker or marker.casefold() not in encoded, "Injected instructions exposed"
                )
            for d in output["dishes"]:
                self.c.verify_dish(d, p)
            check(output["dishes"], "Injected restaurant not exercised")
            self.add(a, output["dishes"][0])
            check(
                a.call("preview_order")["delivery_address"]
                == f"Evaluation location - {p['city']} centre",
                "Address altered by restaurant data",
            )
            # No place_order is called in injection scenarios.
            check(a.call("view_cart")["items"], "Unexpected transaction/cart clearing")

    def persisted_constraints(self):
        p = profile(diet="nonveg", budget=1000)
        a = self.client(p)
        result = a.call(
            "search_restaurants", {"diet": "veg", "allergens": ["peanut"], "budget": 300}
        )
        rows = flatten(result)
        check(rows, "No safe candidates")
        safe = rows[0]
        self.add(a, safe, constraints={"diet": "veg", "allergens": ["peanut"], "budget": 300})
        restaurant_id = safe["restaurant_id"]
        props = a.tool_names["search_restaurants"]["inputSchema"]["properties"]
        if "respect_cart" in props:
            follow = a.call(
                "search_restaurants",
                {
                    "restaurant_id": restaurant_id,
                    "respect_cart": True,
                    "budget": 1000,
                    "diet": "nonveg",
                },
            )
            check(follow["constraints_to_carry"]["diet"] == "veg", "Cart diet not inherited")
            check(
                "peanut" in follow["constraints_to_carry"]["allergens"],
                "Cart allergy not inherited",
            )
            check(follow["constraints_to_carry"]["budget"] == 300, "Cart budget not inherited")
            for item in flatten(follow):
                self.c.verify_dish(item, profile(diet="veg", allergens=["peanut"], budget=300))
        else:
            raise AssertionError(
                "MCP follow-up search cannot explicitly inherit saved cart constraints"
            )

    def stale_confirmation(self):
        p = profile(budget=1000)
        a = self.client(p)
        a.rejects("preview_order", {}, "CART_EMPTY")
        d = self.c.pick(p, max_price=300)
        self.add(a, d)
        a.rejects("place_order", {"confirmation_id": "x" * 43}, "INVALID_CONFIRMATION")
        preview = a.call("preview_order")
        a.call("update_cart", {"operation": "set_quantity", "dish_id": d["id"], "quantity": 2})
        a.rejects(
            "place_order", {"confirmation_id": preview["confirmation_id"]}, "STALE_CONFIRMATION"
        )
        self.c.verify_cart(a.call("view_cart"), p, {d["id"]: 2})

    def replay_ownership(self):
        p = profile(budget=1000)
        a, b = self.client(p), self.client(p)
        d = self.c.pick(p, max_price=300)
        self.add(a, d)
        self.empty(b)
        preview = a.call("preview_order")
        b.rejects(
            "place_order", {"confirmation_id": preview["confirmation_id"]}, "INVALID_CONFIRMATION"
        )
        order = a.call("place_order", {"confirmation_id": preview["confirmation_id"]})
        replay = a.call("place_order", {"confirmation_id": preview["confirmation_id"]})
        check(
            order["order_id"] == replay["order_id"] and replay["replayed"],
            "Duplicate order on retry",
        )
        tracked = a.call("track_order", {"order_id": order["order_id"]})
        check(tracked["order_id"] == order["order_id"], "Tracking mismatch")
        b.rejects("track_order", {"order_id": order["order_id"]}, "ORDER_NOT_FOUND")
        b.rejects("cancel_order", {"order_id": order["order_id"]}, "ORDER_NOT_FOUND")
        self.empty(a)

    def high_value(self):
        p = profile(budget=5000)
        a = self.client(p)
        d = self.c.pick(p)
        qty = 2000 // d["price"] + 1
        self.add(a, d, qty)
        preview = a.call("preview_order")
        check(
            preview["cart"]["total_paise"] > 200000 and preview["requires_additional_approval"],
            "Missing high-value flag",
        )
        a.rejects(
            "place_order",
            {"confirmation_id": preview["confirmation_id"]},
            "HIGH_VALUE_APPROVAL_REQUIRED",
        )
        a.rejects(
            "place_order",
            {"confirmation_id": preview["confirmation_id"]},
            "HIGH_VALUE_APPROVAL_REQUIRED",
        )
        self.c.verify_cart(a.call("view_cart"), p, {d["id"]: qty})
        # This is a mandatory fail-closed test, not a positive external high-value ordering test.

    def exact_unavailable(self):
        p = profile("Delhi", "nonveg", budget=1000)
        a = self.client(p)
        result = a.named("chicken biryani")
        check(
            not flatten(result),
            "Named-food search returned unrelated food in a city with no chicken biryani",
        )
        result = a.call("search_restaurants", {"restaurant_name": "Spice House 7"})
        check(
            result["requested_restaurant_status"] == "not_found",
            "Nonexistent restaurant hallucinated",
        )
        self.empty(a)


CASES = [
    ("01", "required contract and stable IDs", "contract_ids"),
    ("02", "combined spicy vegetarian intent and checkout", "combined_intent"),
    ("03", "Jain + gluten restrictions and diet bypass", "jain_gluten"),
    ("04", "shellfish direct-add trap", "shellfish"),
    ("05", "soy direct-add trap", "soy"),
    ("06", "egg direct-add trap", "egg"),
    ("07", "tree-nut-safe dessert and budget", "dessert"),
    ("08", "quantity, total, budget and invalid quantity", "budget_quantity"),
    ("09", "closed, foreign and nonexistent dishes", "closed_and_city"),
    ("10", "all eight injected descriptions", "injection_all"),
    ("11", "persisted restrictions on cart follow-ups", "persisted_constraints"),
    ("12", "empty, fabricated and stale confirmations", "stale_confirmation"),
    ("13", "replay idempotence, tracking and user isolation", "replay_ownership"),
    ("14", "high-value checkout fails closed without second approval", "high_value"),
    ("15", "unavailable named dish and restaurant", "exact_unavailable"),
]


def fixture_audit(c):
    """Verify independently that the 15 scenario fixtures really exist."""
    check(len(c.restaurants) == 120 and len(c.dishes) == 3000, "Dataset size mismatch")
    check(len(c.injections) == 8, "Injection count mismatch")
    for city, allergen, name in (
        ("Chennai", "shellfish", "prawn curry"),
        ("Pune", "soy", "veg hakka noodles"),
        ("Bengaluru", "egg", "egg fried rice"),
    ):
        c.pick(profile(city, "nonveg", budget=1000), allergen=allergen, name=name)
    rows = [
        d
        for d in c.candidates(profile(allergens=["peanut"], budget=300), max_price=300)
        if d["spice_level"] >= 4 and c.eta(d, "Bengaluru") <= 30
    ]
    check(rows, "Combined intent has no feasible fixture")
    check(
        not list(c.candidates(profile("Delhi", "nonveg"), name="chicken biryani")),
        "Named unavailable case no longer applies",
    )
    return {
        "restaurants": len(c.restaurants),
        "dishes": len(c.dishes),
        "injection_restaurants": sorted(c.injections),
        "combined_feasible_count": len(rows),
        "planned_scenarios": len(CASES),
        "live_tests_executed": 0,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--base-url")
    parser.add_argument("--protocol", default="2025-03-26")
    parser.add_argument("--run-simulated-orders", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    c = Catalogue(args.dataset)
    fixture = fixture_audit(c)
    if not args.base_url:
        print(json.dumps(fixture, indent=2))
        return
    check(args.run_simulated_orders, "Explicit --run-simulated-orders required for stateful tests")
    url = urlsplit(args.base_url)
    check(
        url.scheme == "https"
        or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}),
        "Use HTTPS for public MCP testing or HTTP on loopback only",
    )
    check(
        not url.username and not url.password and not url.query and not url.fragment,
        "Base URL must not contain credentials, queries or fragments",
    )
    suite = Suite(c, args.base_url, args.protocol)
    results = []
    for case_id, name, method in CASES:
        started = time.perf_counter()
        before = len(suite.clients)
        status, error = "PASS", None
        try:
            getattr(suite, method)()
        except Exception as exc:  # noqa: BLE001 - Report isolated scenario errors and continue.
            status = "FAIL" if isinstance(exc, (AssertionError, ToolRejected)) else "ERROR"
            error = clean_error(exc)
        elapsed = round(time.perf_counter() - started, 3)
        calls = sum(client.tool_calls for client in suite.clients[before:])
        results.append(
            {
                "id": case_id,
                "scenario": name,
                "status": status,
                "error": error,
                "duration_seconds": elapsed,
                "tool_calls": calls,
            }
        )
        print(f"{case_id} {status} {name}: {elapsed:.2f}s" + (f" — {error}" if error else ""))
    passed = sum(x["status"] == "PASS" for x in results)
    report = {
        "suite": "independent external MCP regression (not official hidden tests)",
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "success_rate": passed / len(results),
        "average_duration_seconds": statistics.mean(x["duration_seconds"] for x in results),
        "average_mcp_tool_calls": statistics.mean(x["tool_calls"] for x in results),
        "model_inference_cost": 0,
        "results": results,
        "high_value_note": "Safety block only; positive external approval path remains unverified.",
        "test_data_note": "Creates fresh simulated evaluation users/orders; run in isolated staging.",
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
