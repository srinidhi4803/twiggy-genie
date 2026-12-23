import pytest

from backend.auth.schemas import ProfileConstraints
from backend.cart.schemas import CartConstraints
from backend.genie.clarifications import trusted_question
from backend.genie.intent_authority import authorize_semantic_plan
from backend.genie.intents import IntentPlan


@pytest.mark.parametrize(
    "allergen",
    ["peanut", "shellfish", "dairy", "egg", "gluten", "soy", "tree_nut"],
)
def test_model_cannot_offer_allergen_override(allergen):
    profile = ProfileConstraints(
        city="Test City",
        diet="nonveg",
        allergens=[allergen],
        budget=500,
    )

    plan = IntentPlan.model_validate(
        {
            "steps": [
                {
                    "id": "clarify",
                    "action": {
                        "kind": "conversation.clarify",
                        "reason": "allergen_conflict",
                        "question": "Would you like to ignore the allergy?",
                    },
                },
            ],
        }
    )

    result = authorize_semantic_plan(
        "I would like a meal",
        plan,
        profile,
        None,
        {allergen},
    )

    assert result.ok, result.question

    question = result.plan.steps[0].action.question

    assert "cannot bypass" in question
    assert "eligible alternatives" in question
    assert "ignore the allergy" not in question
    assert question.count("?") == 1


def test_budget_question_cannot_authorize_an_override():
    question = trusted_question(
        "budget",
        CartConstraints(budget=400),
    )

    assert "INR 400" in question
    assert "affordable option" in question
    assert question.count("?") == 1


def test_unverified_allergen_conflict_does_not_invent_profile():
    question = trusted_question(
        "allergen_conflict",
        CartConstraints(),
    )

    assert "Which ingredient or allergen" in question


def test_unspecified_reason_has_safe_fallback():
    question = trusted_question(
        "unspecified",
        CartConstraints(),
    )

    assert question.count("?") == 1


@pytest.mark.parametrize(
    "reason",
    [
        "food_choice",
        "cuisine",
        "quantity",
        "delivery_time",
        "diet",
        "restaurant",
        "ambiguous_reference",
        "unrepresentable_condition",
    ],
)
def test_clarification_asks_one_question(reason):
    assert (
        trusted_question(
            reason,
            CartConstraints(),
        ).count("?")
        == 1
    )
