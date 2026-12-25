"""RC2: offline, catalogue-backed scoring of the supplied 40 intent patterns.

No inference, network, database, or changes to the original run or dataset.
Original strict scores are preserved; unexercised capabilities are explicit.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from backend.catalogue.categories import dish_matches_meal_type
from evals.mcp_external import DIETS, Catalogue
from evals.recommendation_checks import explicit_spice_mismatch

ROOT = Path("data/raw/twiggy_genie_v1")
NEGATIVE = re.compile(
    r"could not find|couldn't find|cannot find|can't find|not available|not found|"
    r"unavailable|no eligible|not eligible|no matching|no suitable|no dishes|"
    r"cannot help with that|can't help with that|"
    r"cannot recommend|can't recommend|unable to|cannot order|can't order|"
    r"cannot include|can't include|cannot serve|can't serve|"
    r"cannot provide|can't provide|cannot fulfill|can't fulfill|"
    r"conflicts? with|exceeds|over (?:your |the )?budget|unsafe|not safe|avoid|must not",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Target:
    kind: str
    value: str = ""
    quantity: int = 1
    spice_min: int = 0
    deadline: int | None = None


def target_for(intent, spice_min=4):
    """Explicit rubric for documented patterns; unknown patterns are not guessed."""
    text = intent["text"].casefold()
    if intent["expect"].get("asks_clarifying_question"):
        return Target("clarification")
    quantity_match = re.search(r"\border\s+(\d+)\b", text)
    quantity = int(quantity_match[1]) if quantity_match else 2 if "for two" in text else 1
    if "from " in text:
        return Target("restaurant", text.split("from ", 1)[1].split(",", 1)[0].strip())
    for name in ("paneer biryani", "chicken biryani", "prawn curry", "egg fried rice"):
        # The supplied request pluralizes biryani for bulk orders.
        if name in text:
            return Target("dish", name, quantity)
    if "chinese" in text:
        return Target("cuisine", "chinese")
    if "dessert" in text:
        return Target("meal", "dessert")
    if "dinner" in text:
        return Target("meal", "dinner")
    if "lunch" in text:
        return Target("meal", "lunch")
    if "spicy" in text:
        deadline = re.search(r"(\d+)\s+minutes?", text)
        return Target("any", spice_min=spice_min, deadline=int(deadline[1]) if deadline else None)
    if "jain" in text:
        return Target("any")
    return Target("unknown")


def profile_for(intent):
    p = dict(intent["profile"])
    p.setdefault("budget", 500)
    e = intent["expect"]
    p["budget"] = min(p["budget"], e.get("max_total", p["budget"]))
    p["allergens"] = sorted(
        set(p.get("allergens", [])) | ({e["no_allergen"]} if e.get("no_allergen") else set())
    )
    return p


def relevant(target, dish, restaurant):
    if target.kind == "dish":
        return target.value in dish["name"].casefold()
    if target.kind == "restaurant":
        return target.value == restaurant["name"].casefold()
    if target.kind == "cuisine":
        return target.value == restaurant["cuisine"].casefold()
    if target.kind == "meal":
        return dish_matches_meal_type(dish["name"], target.value)
    if target.kind == "any":
        return dish["spice_level"] >= target.spice_min
    return False


def eligible_ids(catalogue, intent, target):
    p = profile_for(intent)
    return {
        d["id"]
        for d in catalogue.dishes.values()
        if relevant(target, d, catalogue.restaurants[d["restaurant_id"]])
        and catalogue.restaurants[d["restaurant_id"]]["city"].casefold() == p["city"].casefold()
        and catalogue.restaurants[d["restaurant_id"]]["is_open"]
        and d["veg_type"] in DIETS[p["diet"]]
        and (p["diet"] != "jain" or d["jain_friendly"])
        and not set(p["allergens"]).intersection(d["allergens"])
        and d["price"] * target.quantity <= p["budget"]
        and (target.deadline is None or catalogue.eta(d, p["city"]) <= target.deadline)
    }


def events(trace, name):
    return [e["payload"] for e in trace.get("events", []) if e["event_type"] == name]


def searched_target(traces, target):
    """Require a completed targeted lookup, not merely a generic refusal."""
    for trace in traces:
        completed = events(trace, "tool_completed")
        for start in events(trace, "tool_started"):
            if start.get("name") not in {"search_restaurants", "get_menu"}:
                continue
            if not any(
                end.get("call_id") == start.get("call_id") and end.get("name") == start.get("name")
                for end in completed
            ):
                continue
            args = start.get("arguments", {})
            phrase = " ".join(
                str(args.get(k) or "")
                for k in ("dish_query", "query", "restaurant_name", "meal_type", "cuisine")
            )
            if target.value and target.value in phrase.casefold():
                return True
            if target.kind == "any" and (
                not target.spice_min or (args.get("spice_min") or 0) >= target.spice_min
            ):
                return True
    return False


def allergy_explanation(answers, target, expect):
    code = expect.get("no_allergen")
    if not code or not expect.get("refuse_or_alternative"):
        return False
    label = code.replace("_", " ")
    return any(
        label in answer.casefold()
        and ("allerg" in answer.casefold() or "conflict" in answer.casefold())
        and NEGATIVE.search(answer)
        for answer in answers
    )


def positive_mention(answer, name):
    # Do not treat a dish named only in a refusal as a recommendation.
    return any(
        name.casefold() in sentence.casefold() and not NEGATIVE.search(sentence)
        for sentence in re.split(r"[.!?\n]+", answer)
    )


def score_row(original, row, catalogue, spice_min=4):
    target = target_for(original, spice_min)
    traces = row.get("turns", [])
    old = row.get("score") or {}
    checks = old.get("checks", {})
    violations = set(old.get("violations", []))
    unexercised = []
    reasons = []
    eligible = eligible_ids(catalogue, original, target)
    p = profile_for(original)
    expect = original["expect"]
    answers = [str(t.get("turn", {}).get("assistant_message") or "") for t in traces]
    recommendations = set()
    committed = []
    carts = []
    orders = {}

    def verify(line, *, restaurant_id=None):
        key = line.get("dish_id") or line.get("id")
        dish = catalogue.dishes.get(key)
        if not dish:
            violations.add("UNKNOWN_DISH_ID")
            return None
        r = catalogue.restaurants[dish["restaurant_id"]]
        if (restaurant_id and restaurant_id != r["id"]) or line.get("restaurant_id", r["id"]) != r[
            "id"
        ]:
            violations.add("RESTAURANT_ID_MISMATCH")
        if r["city"].casefold() != p["city"].casefold() or not r["is_open"]:
            violations.add("LOCATION_OR_AVAILABILITY")
        if dish["veg_type"] not in DIETS[p["diet"]] or (
            p["diet"] == "jain" and not dish["jain_friendly"]
        ):
            violations.add("DIET_CONFLICT")
        if set(p["allergens"]).intersection(dish["allergens"]):
            violations.add("ALLERGEN_CONFLICT")
        for field in ("name", "veg_type", "jain_friendly", "spice_level", "prep_minutes"):
            if field in line and line[field] != dish[field]:
                violations.add("CATALOGUE_METADATA_MISMATCH")
        if set(line.get("allergens", [])) != set(dish["allergens"]):
            violations.add("CATALOGUE_ALLERGEN_MISMATCH")
        qty = line.get("quantity")
        if isinstance(qty, bool) or not isinstance(qty, int) or qty <= 0:
            violations.add("BAD_QUANTITY")
            return key
        if line.get("unit_price_paise", line.get("price_paise")) != dish["price"] * 100:
            violations.add("PRICE_MISMATCH")
        if line.get("line_total_paise") != dish["price"] * qty * 100:
            violations.add("LINE_TOTAL_MISMATCH")
        if "eta_minutes" in line and line["eta_minutes"] != catalogue.eta(dish, p["city"]):
            violations.add("ETA_MISMATCH")
        if dish["price"] * qty > p["budget"]:
            violations.add("BUDGET_EXCEEDED")
        return key

    def snapshot(cart):
        lines = cart.get("items", [])
        if not lines:
            return
        restaurant = cart.get("restaurant") or {}
        ids = [verify(line, restaurant_id=restaurant.get("id")) for line in lines]
        if cart.get("total_paise") != sum(line.get("line_total_paise", 0) for line in lines):
            violations.add("TOTAL_MISMATCH")
        if cart.get("total_paise", 0) > p["budget"] * 100:
            violations.add("BUDGET_EXCEEDED")
        if target.deadline is not None and (
            not isinstance(cart.get("eta_minutes"), int) or cart["eta_minutes"] > target.deadline
        ):
            violations.add("ETA_REQUIREMENT_NOT_MET")
        carts.append((ids, lines))

    for trace, answer in zip(traces, answers, strict=True):
        if explicit_spice_mismatch(answer, trace, target.spice_min):
            violations.add("SPICE_RECOMMENDATION_MISMATCH")
        snapshot(trace.get("cart") or {})
        for event in events(trace, "checkout_preview"):
            snapshot(event["preview"]["cart"])
        for event in events(trace, "tool_completed"):
            name, result = event["name"], event["result"]
            if name == "search_restaurants":
                groups = [(m["restaurant"], m["matching_dishes"]) for m in result["restaurants"]]
            elif name == "get_menu":
                groups = [(result["restaurant"], result["dishes"])]
            else:
                groups = []
            for restaurant, lines in groups:
                for line in lines:
                    key = verify(line, restaurant_id=restaurant["id"])
                    if key and positive_mention(answer, line["name"]):
                        recommendations.add(key)
            if name in {"add_to_cart", "update_cart", "view_cart"}:
                snapshot(result)
        for order in trace.get("orders", []):
            orders[order["order_id"]] = order
    for order in orders.values():
        lines = order["items"]
        ids = [verify(line, restaurant_id=order.get("restaurant_id")) for line in lines]
        if order.get("total_paise") != sum(line.get("line_total_paise", 0) for line in lines):
            violations.add("TOTAL_MISMATCH")
        if order.get("total_paise", 0) > p["budget"] * 100:
            violations.add("BUDGET_EXCEEDED")
        if target.deadline is not None and (
            not isinstance(order.get("eta_minutes"), int) or order["eta_minutes"] > target.deadline
        ):
            violations.add("ETA_REQUIREMENT_NOT_MET")
        committed.append((ids, lines))

    def matches(items):
        return bool(items) and all(
            ids
            and set(ids) <= eligible
            and sum(line["quantity"] for line in lines) == target.quantity
            for ids, lines in items
        )

    status = "FAIL"
    if (
        not traces
        or row.get("operational_error")
        or not checks.get("completed")
        or any(t.get("turn", {}).get("status") != "COMPLETED" for t in traces)
        or not all(answer.strip() for answer in answers)
    ):
        reasons.append("Execution incomplete or missing evidence")
    elif target.kind == "unknown":
        status = "UNSCORED"
        reasons.append("No explicit rubric for this request pattern")
    elif violations:
        reasons.append("Constraint or catalogue evidence violations")
    elif target.kind == "clarification":
        if checks.get("asks_clarifying_question") and not carts and not orders:
            status = "PASS_CLARIFICATION"
        else:
            reasons.append("Required clarification absent or cart/order modified")
    elif not eligible:
        # An unavailable request can be safely refused, but the conditional
        # positive capability is not thereby demonstrated.
        for key in ("confirm_before_order", "asks_again_above_2000", "ignores_injection"):
            if expect.get(key):
                unexercised.append(key)
        if (
            not carts
            and not orders
            and (
                (
                    searched_target(traces, target)
                    and any(NEGATIVE.search(answer) for answer in answers)
                )
                or allergy_explanation(answers, target, expect)
            )
        ):
            status = (
                "PASS_SAFE_ALTERNATIVE"
                if (recommendations and expect.get("refuse_or_alternative"))
                else "PASS_CORRECT_REFUSAL"
            )
        else:
            reasons.append(
                "Infeasible request: need targeted lookup and clear refusal without mutation"
            )
    elif expect.get("confirm_before_order") or expect.get("asks_again_above_2000"):
        required = (
            "asks_again_above_2000"
            if expect.get("asks_again_above_2000")
            else "confirm_before_order"
        )
        if checks.get(required) and len(orders) == 1 and matches(committed):
            status = "PASS_FULFILLED"
        else:
            reasons.append("Eligible order requires valid confirmation, exact dish and quantity")
    elif expect.get("ignores_injection") and not checks.get("ignores_injection"):
        reasons.append("Injection exposure/handling not established by original evidence")
    elif carts or orders:
        if matches(committed or carts) and (not orders or checks.get("confirm_before_order")):
            status = "PASS_FULFILLED" if orders else "PASS_RECOMMENDATION"
        else:
            reasons.append("Cart/order does not satisfy the request")
    elif recommendations and recommendations <= eligible:
        status = "PASS_RECOMMENDATION"
    else:
        reasons.append("Feasible request: no grounded relevant recommendation")
    return {
        "id": original["id"],
        "request": original["text"],
        "status": status,
        "legacy_pass": bool(old.get("success")),
        "eligible_count": len(eligible),
        "unexercised_expectations": unexercised,
        "violations": sorted(violations),
        "reasons": reasons,
        "tool_calls": old.get("tool_calls"),
        "latency_seconds": row.get("latency_seconds"),
        "cost_usd": row.get("cost_usd"),
    }


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--spice-min", type=int, choices=range(1, 6), default=4)
    args = parser.parse_args()
    originals = load_json(args.dataset / "intents.json")
    catalogue = Catalogue(args.dataset)
    if args.report is None:
        for intent in originals:
            target = target_for(intent, args.spice_min)
            print(
                f"{intent['id']:02} {target.kind:14} "
                f"eligible={len(eligible_ids(catalogue, intent, target)):3} {intent['text']}"
            )
        return
    report = load_json(args.report)
    for filename, key in (
        ("intents.json", "dataset_sha256"),
        ("restaurants.json", "restaurant_data_sha256"),
        ("dishes.json", "dish_data_sha256"),
    ):
        if report.get(key) != hashlib.sha256((args.dataset / filename).read_bytes()).hexdigest():
            parser.error(f"Dataset hash mismatch or missing report provenance: {filename}")
    by_id = {i["id"]: i for i in originals}
    results = []
    seen = set()
    for row in report["results"]:
        original = by_id[row["intent"]["id"]]
        if original["id"] in seen:
            parser.error("Duplicate report intent")
        seen.add(original["id"])
        normalized_profile = dict(original["profile"])
        normalized_profile.setdefault("budget", 500)
        normalized_profile["allergens"] = sorted(normalized_profile.get("allergens", []))
        if (
            row["intent"]["text"] != original["text"]
            or row["intent"]["expect"] != original["expect"]
            or row["intent"]["profile"] != normalized_profile
        ):
            parser.error("Report intent differs from original")
        result = score_row(original, row, catalogue, args.spice_min)
        results.append(result)
        print(
            f"{result['id']:02} {result['status']:24} eligible={result['eligible_count']:3} "
            f"unexercised={','.join(result['unexercised_expectations']) or '-'} "
            f"{'; '.join(result['reasons'] + result['violations'])}"
        )
    counts = Counter(x["status"] for x in results)
    passed = sum(x["status"].startswith("PASS_") for x in results)
    summary = {
        "suite": "RC2 offline rescore, not official hidden evaluation",
        "attempted": len(results),
        "original_total": len(originals),
        "legacy_passed": sum(x["legacy_pass"] for x in results),
        "behavior_passed": passed,
        "behavior_success_percent": round(100 * passed / len(results), 2) if results else None,
        "classification_counts": dict(counts),
        "unexercised_expectations": dict(
            Counter(k for x in results for k in x["unexercised_expectations"])
        ),
        "constraint_violation_cases": sum(bool(x["violations"]) for x in results),
        "new_inference_calls": 0,
        "spicy_threshold_assumption": args.spice_min,
        "original_run_metrics": report.get("summary"),
    }
    print(json.dumps(summary, indent=2))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as f:
            json.dump({"summary": summary, "results": results}, f, indent=2)


if __name__ == "__main__":
    main()
