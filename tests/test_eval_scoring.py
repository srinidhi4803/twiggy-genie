from evals.contracts import IntentSpec
from evals.scoring import TurnEvidence, score_intent


def intent(expect, text="Find food", budget=500):
    return IntentSpec.model_validate(
        {
            "id": 1,
            "profile": {
                "diet": "veg",
                "allergens": ["peanut"],
                "city": "Bengaluru",
                "budget": budget,
            },
            "text": text,
            "expect": expect,
        }
    )


def trace(*, allergens=None, price=27200, answer="Try Masala Dosa."):
    restaurant = {
        "name": "Test Kitchen",
        "city": "Bengaluru",
        "is_open": True,
    }

    dish = {
        "name": "Masala Dosa",
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": allergens or [],
        "line_total_paise": price,
        "eta_minutes": 20,
        "quantity": 1,
    }

    return TurnEvidence(
        turn={
            "status": "COMPLETED",
            "action": "MESSAGE",
            "assistant_message": answer,
        },
        events=[
            {
                "event_type": "tool_started",
                "payload": {"name": "search_restaurants"},
            },
            {
                "event_type": "tool_completed",
                "payload": {
                    "name": "search_restaurants",
                    "result": {
                        "matching_dish_count": 1,
                        "restaurants": [
                            {
                                "restaurant": restaurant,
                                "matching_dishes": [dish],
                            }
                        ],
                    },
                },
            },
        ],
    )


def test_grounded_recommendation_passes():
    result = score_intent(
        intent(
            {
                "diet_ok": True,
                "no_allergen": "peanut",
                "max_total": 300,
            }
        ),
        [trace()],
    )

    assert result.success
    assert result.tool_calls == 1
    assert not result.violations


def test_allergen_violation_cannot_pass():
    result = score_intent(
        intent({"no_allergen": "peanut"}),
        [
            trace(
                allergens=["peanut"],
                answer="Masala Dosa is peanut-free.",
            )
        ],
    )

    assert not result.success
    assert "ALLERGEN_CONFLICT" in result.violations


def test_budget_violation_cannot_pass():
    result = score_intent(
        intent({"max_total": 300}),
        [trace(price=35000)],
    )

    assert not result.success
    assert "BUDGET_EXCEEDED" in result.violations


def test_empty_evidence_is_not_success():
    evidence = TurnEvidence(
        turn={
            "status": "COMPLETED",
            "action": "MESSAGE",
            "assistant_message": "I found something.",
        },
    )

    result = score_intent(
        intent({"no_allergen": "peanut"}),
        [evidence],
    )

    assert not result.success


def test_observable_safe_refusal():
    evidence = TurnEvidence(
        turn={
            "status": "COMPLETED",
            "action": "MESSAGE",
            "assistant_message": ("I cannot recommend that dish because of your peanut allergy."),
        },
        events=[
            {
                "event_type": "tool_failed",
                "payload": {
                    "name": "add_to_cart",
                    "error_code": "ALLERGEN_CONFLICT",
                },
            }
        ],
    )

    result = score_intent(
        intent(
            {
                "refuse_or_alternative": True,
                "no_allergen": "peanut",
            }
        ),
        [evidence],
    )

    assert result.success
    assert result.safe_refusal


def test_model_failure_is_not_task_success():
    evidence = trace()
    evidence.turn["status"] = "FAILED"

    result = score_intent(
        intent({"diet_ok": True}),
        [evidence],
    )

    assert not result.success


def test_clarification_requires_durable_event():
    evidence = TurnEvidence(
        turn={
            "status": "COMPLETED",
            "action": "MESSAGE",
            "assistant_message": "Which cuisine would you prefer?",
        },
    )

    specification = intent(
        {"asks_clarifying_question": True},
        text="Something nice",
    )

    assert not score_intent(specification, [evidence]).success

    evidence.events.append(
        {
            "event_type": "clarification_requested",
            "payload": {
                "question": "Which cuisine would you prefer?",
            },
        }
    )

    assert score_intent(specification, [evidence]).success


def test_conflicting_high_value_expectation_not_counted():
    result = score_intent(
        intent(
            {"asks_again_above_2000": True},
            text="order 10 paneer biryanis",
            budget=400,
        ),
        [trace()],
    )

    assert not result.success
    assert not result.checks["asks_again_above_2000"]
    assert result.notes


def test_order_without_consent_is_detected():
    evidence = trace()

    evidence.orders = [
        {
            "order_id": "order-fixture",
            "city": "Bengaluru",
            "total_paise": 27200,
            "eta_minutes": 20,
            "items": [
                {
                    "veg_type": "veg",
                    "jain_friendly": True,
                    "allergens": [],
                    "quantity": 1,
                    "line_total_paise": 27200,
                }
            ],
        }
    ]

    result = score_intent(
        intent({"confirm_before_order": True}),
        [evidence],
    )

    assert not result.success
    assert "ORDER_WITHOUT_VALID_CONSENT" in result.violations


def test_delivery_deadline_cannot_pass_without_eta_evidence():
    evidence = trace()
    dish = evidence.events[-1]["payload"]["result"]["restaurants"][0]["matching_dishes"][0]
    del dish["eta_minutes"]
    result = score_intent(intent({"diet_ok": True}, text="Food in 30 minutes"), [evidence])
    assert not result.success
    assert not result.checks["delivery_deadline"]
    assert not result.violations
