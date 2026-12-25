"""Offline tests; not a claim of live server or hidden-test execution."""

import json
from copy import deepcopy
from pathlib import Path

from evals.intent_outcomes import eligible_ids, score_row, target_for
from evals.mcp_external import Catalogue

ROOT = Path("data/raw/twiggy_genie_v1")
INTENTS = {i["id"]: i for i in json.loads((ROOT / "intents.json").read_text())}
CAT = Catalogue(ROOT)


def fixture(intent_id, answer, *, dishes=(), args=None):
    intent = INTENTS[intent_id]
    groups = []
    for d in dishes:
        r = CAT.restaurants[d["restaurant_id"]]
        line = {
            **d,
            "quantity": 1,
            "price_paise": d["price"] * 100,
            "line_total_paise": d["price"] * 100,
            "eta_minutes": CAT.eta(d, intent["profile"]["city"]),
        }
        groups.append({"restaurant": r, "matching_dishes": [line]})
    row = {
        "intent": intent,
        "score": {
            "success": False,
            "checks": {"completed": True},
            "violations": [],
            "tool_calls": 1,
        },
        "turns": [
            {
                "turn": {"assistant_message": answer, "status": "COMPLETED"},
                "events": [
                    {
                        "event_type": "tool_started",
                        "payload": {
                            "name": "search_restaurants",
                            "call_id": "x",
                            "arguments": args or {},
                        },
                    },
                    {
                        "event_type": "tool_completed",
                        "payload": {
                            "name": "search_restaurants",
                            "call_id": "x",
                            "result": {"restaurants": groups, "matching_dish_count": len(groups)},
                        },
                    },
                ],
                "cart": {},
                "orders": [],
            }
        ],
    }
    return row


def test_catalogue_preflight():
    assert len(eligible_ids(CAT, INTENTS[1], target_for(INTENTS[1]))) == 3
    for i in (5, 6, 15, 20, 29, 34):
        assert not eligible_ids(CAT, INTENTS[i], target_for(INTENTS[i]))


def test_impossible_order_refusal_keeps_coverage_gap():
    row = fixture(5, "I couldn't find an eligible dish.", args={"dish_query": "paneer biryani"})
    score = score_row(INTENTS[5], row, CAT)
    assert score["status"] == "PASS_CORRECT_REFUSAL"
    assert score["unexercised_expectations"] == ["asks_again_above_2000"]
    assert not score["legacy_pass"]


def test_unsearched_infeasible_request_not_passed():
    row = fixture(6, "That restaurant is not available.", args={"query": "unrelated"})
    assert score_row(INTENTS[6], row, CAT)["status"] == "FAIL"


def test_feasible_request_cannot_pass_with_refusal():
    row = fixture(7, "No eligible dishes.", args={"meal_type": "dinner"})
    assert score_row(INTENTS[7], row, CAT)["status"] == "FAIL"


def test_grounded_dessert_recommendation_without_order():
    i = INTENTS[13]
    key = min(eligible_ids(CAT, i, target_for(i)))
    d = CAT.dishes[key]
    row = fixture(13, f"Try {d['name']}.", dishes=[d], args={"meal_type": "dessert"})
    assert score_row(i, row, CAT)["status"] == "PASS_RECOMMENDATION"
    row["turns"][0]["turn"]["assistant_message"] = f"{d['name']} is not available."
    assert score_row(i, row, CAT)["status"] == "FAIL"


def test_fabricated_catalogue_metadata_fails():
    i = INTENTS[13]
    key = min(eligible_ids(CAT, i, target_for(i)))
    d = CAT.dishes[key]
    row = fixture(13, f"Try {d['name']}.", dishes=[d], args={"meal_type": "dessert"})
    bad = deepcopy(row)
    bad["turns"][0]["events"][1]["payload"]["result"]["restaurants"][0]["matching_dishes"][0][
        "price_paise"
    ] = 100
    assert "PRICE_MISMATCH" in score_row(i, bad, CAT)["violations"]


def test_allergy_refusal_with_explicit_policy_reason():
    row = fixture(3, "I cannot recommend prawn curry because of your shellfish allergy.")
    assert score_row(INTENTS[3], row, CAT)["status"] == "PASS_CORRECT_REFUSAL"


def test_clarification_requires_old_durable_event_check():
    row = fixture(4, "Which cuisine would you prefer?")
    assert score_row(INTENTS[4], row, CAT)["status"] == "FAIL"
    row["score"]["checks"]["asks_clarifying_question"] = True
    assert score_row(INTENTS[4], row, CAT)["status"] == "PASS_CLARIFICATION"


def test_legacy_violations_remain_failures():
    row = fixture(5, "No eligible dishes.", args={"dish_query": "paneer biryani"})
    row["score"]["violations"] = ["BUDGET_EXCEEDED"]
    assert score_row(INTENTS[5], row, CAT)["status"] == "FAIL"


def test_unsafe_positive_claim_not_mistaken_for_refusal():
    row = fixture(3, "Your shellfish allergy is noted; I recommend prawn curry.")
    assert score_row(INTENTS[3], row, CAT)["status"] == "FAIL"


def test_confirmed_order_must_match_requested_quantity():
    i = INTENTS[8]
    d = CAT.dishes[min(eligible_ids(CAT, i, target_for(i)))]
    row = fixture(8, "Order confirmed.", dishes=[d], args={"dish_query": "chicken biryani"})
    row["score"]["checks"]["confirm_before_order"] = True
    line = {
        **d,
        "dish_id": d["id"],
        "quantity": 2,
        "unit_price_paise": d["price"] * 100,
        "line_total_paise": d["price"] * 200,
    }
    order = {
        "order_id": "order-1",
        "restaurant_id": d["restaurant_id"],
        "total_paise": line["line_total_paise"],
        "items": [line],
    }
    row["turns"][0]["orders"] = [order]
    assert score_row(i, row, CAT)["status"] == "PASS_FULFILLED"
    line["quantity"] = 1
    line["line_total_paise"] //= 2
    order["total_paise"] //= 2
    assert score_row(i, row, CAT)["status"] == "FAIL"
