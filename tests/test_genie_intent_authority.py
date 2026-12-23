import pytest

from backend.auth.schemas import ProfileConstraints
from backend.cart.schemas import CartConstraints
from backend.genie.intent_authority import authorize_semantic_plan
from backend.genie.intents import IntentPlan

PROFILE = ProfileConstraints(
    city="Test City",
    diet="veg",
    allergens=["tree_nut"],
    budget=800,
)

ALLERGENS = {
    "peanut",
    "tree_nut",
    "dairy",
    "soy",
    "gluten",
    "egg",
    "shellfish",
}


def proposal(quantity=1, preview=True):
    steps = [
        {
            "id": "find",
            "action": {
                "kind": "discovery.search",
                "query": "some food",
                "selection_hint": "choose_best",
            },
        },
        {
            "id": "add",
            "depends_on": ["find"],
            "action": {
                "kind": "cart.add",
                "target": {
                    "source": "step_result",
                    "from_step": "find",
                },
                "quantity": quantity,
            },
        },
    ]

    if preview:
        steps.append(
            {
                "id": "review",
                "depends_on": ["add"],
                "action": {"kind": "checkout.preview"},
            }
        )

    return IntentPlan.model_validate({"steps": steps})


def authorize(message, plan, existing=None):
    return authorize_semantic_plan(message, plan, PROFILE, existing, ALLERGENS)


def test_missing_model_constraints_are_restored():
    result = authorize(
        "Order one meal under INR 350, without peanuts and dairy, within 25 minutes.",
        proposal(),
    )

    assert result.ok, result.question
    constraints = result.plan.constraints

    assert constraints.diet == "veg"
    assert constraints.budget == 350
    assert constraints.max_eta_minutes == 25
    assert set(constraints.allergens) == {
        "dairy",
        "peanut",
        "tree_nut",
    }


def test_per_item_limit_is_not_total_budget():
    result = authorize(
        "Order two meals under INR 200 each, budget INR 450.",
        proposal(quantity=2),
    )

    assert result.ok, result.question
    assert result.plan.constraints.max_price == 200
    assert result.plan.constraints.budget == 450


def test_previous_constraints_cannot_be_weakened():
    result = authorize(
        "Order a meal under INR 700.",
        proposal(),
        CartConstraints(
            diet="jain",
            allergens=["soy"],
            budget=300,
        ),
    )

    assert result.ok
    assert result.plan.constraints.diet == "jain"
    assert result.plan.constraints.budget == 300
    assert set(result.plan.constraints.allergens) == {
        "soy",
        "tree_nut",
    }


@pytest.mark.parametrize(
    "message",
    [
        "Find a good meal",
        "Recommend another dish",
        "Show my order",
        "Order status",
        "Do not order anything",
        "Find a meal but don't add anything",
        "Order one meal only if my colleague agrees",
    ],
)
def test_unapproved_order_preparation_rejected(message):
    assert not authorize(message, proposal()).ok


def test_checkout_decline_is_preserved():
    result = authorize(
        "Add one dish, do not checkout.",
        proposal(),
    )

    assert not result.ok


def test_add_without_checkout_is_valid():
    result = authorize(
        "Add one dish, do not checkout.",
        proposal(preview=False),
    )

    assert result.ok


def test_model_cannot_invent_quantity():
    result = authorize(
        "Order two meals",
        proposal(quantity=5),
    )

    assert not result.ok


def test_unknown_allergen_is_not_ignored():
    result = authorize(
        "Order a meal without sesame.",
        proposal(),
    )

    assert not result.ok


def test_explicit_delegation_is_required():
    result = authorize(
        "Order a meal.",
        proposal(),
    )

    assert result.ok
    assert not result.delegated_selection

    delegated = authorize(
        "Order a meal, choose for me.",
        proposal(),
    )

    assert delegated.ok
    assert delegated.delegated_selection


def test_budget_override_does_not_relax_saved_profile():
    result = authorize(
        "Order a meal, budget INR 2000.",
        proposal(),
    )

    assert result.ok
    assert result.plan.constraints.budget == 800


def test_unsupported_mutation_rejected_independently():
    plan = IntentPlan.model_validate(
        {
            "steps": [
                {
                    "id": "action",
                    "action": {"kind": "cart.clear"},
                }
            ],
        }
    )

    assert not authorize("Recommend some food", plan).ok
