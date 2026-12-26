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


def with_constraints(*, plan_constraints=None, step_constraints=None):
    payload = proposal().model_dump()

    if plan_constraints is not None:
        payload["constraints"] = plan_constraints

    if step_constraints is not None:
        payload["steps"][0]["action"]["constraints"] = step_constraints

    return IntentPlan.model_validate(payload)


def test_model_rating_floor_removed():
    plan = with_constraints(
        plan_constraints={"min_rating": 4.0},
        step_constraints={
            "min_rating": 4.8,
            "ranking": "rating",
        },
    )

    result = authorize("Order one meal, choose for me.", plan)

    assert result.ok, result.question
    assert result.plan.constraints.min_rating is None

    discovery = result.plan.steps[0].action

    assert discovery.constraints.min_rating is None
    assert discovery.constraints.ranking == "rating"


@pytest.mark.parametrize(
    "message",
    [
        "Order one meal with at least 4.5 stars.",
        "Order one meal with a rating of at least 4.5.",
        "Order one meal rated 4.5 or higher.",
    ],
)
def test_explicit_rating_threshold_preserved(message):
    result = authorize(
        message,
        with_constraints(
            step_constraints={"min_rating": 5.0},
        ),
    )

    assert result.ok, result.question
    assert result.plan.constraints.min_rating == 4.5
    assert result.plan.constraints.budget == PROFILE.budget
    assert result.plan.steps[0].action.constraints.min_rating is None


def test_rating_does_not_become_four_rupee_budget():
    result = authorize(
        "Order one dish with at least four stars, under INR 350.",
        proposal(),
    )

    assert result.ok, result.question
    assert result.plan.constraints.min_rating == 4.0
    assert result.plan.constraints.budget == 350


@pytest.mark.parametrize(
    "message",
    [
        "Order a meal with rating under 4.",
        "Order a meal rated exactly 4.",
        "Order a meal with at least 7 stars.",
        "Order a meal with dish rating of 4.5.",
    ],
)
def test_unsupported_rating_requires_clarification(message):
    assert not authorize(message, proposal()).ok


def test_redundant_per_item_limit_removed():
    result = authorize(
        "Order one meal under INR 350, within 35 minutes.",
        with_constraints(
            step_constraints={
                "max_price": 350,
                "budget": 400,
                "max_eta_minutes": 60,
                "min_rating": 4.0,
            },
        ),
    )

    assert result.ok, result.question

    assert result.plan.constraints.budget == 350
    assert result.plan.constraints.max_eta_minutes == 35
    assert result.plan.constraints.max_price is None

    local = result.plan.steps[0].action.constraints

    assert local.budget is None
    assert local.max_price is None
    assert local.max_eta_minutes is None
    assert local.min_rating is None


@pytest.mark.parametrize(
    "invented",
    [
        {"budget": 50},
        {"max_price": 50},
        {"max_eta_minutes": 10},
    ],
)
@pytest.mark.parametrize("scope", ["plan", "step"])
def test_unverified_numeric_cap_requires_clarification(invented, scope):
    plan = with_constraints(
        plan_constraints=invented if scope == "plan" else None,
        step_constraints=invented if scope == "step" else None,
    )

    result = authorize("Order one meal.", plan)

    assert not result.ok
    assert result.question


def test_explicit_per_item_cap_is_preserved():
    result = authorize(
        "Order two meals under INR 200 each, budget INR 450.",
        proposal(quantity=2),
    )

    assert result.ok
    assert result.plan.constraints.max_price == 200
    assert result.plan.constraints.budget == 450


def test_model_cannot_tighten_explicit_budget():
    result = authorize(
        "Order a meal under INR 350.",
        with_constraints(
            step_constraints={"budget": 150},
        ),
    )

    assert not result.ok


def test_rc6a_misspelled_allergy_is_restored():
    result = authorize("Order one meal WITHOUT PEENUTS and GLUTTEN", proposal())
    assert result.ok, result.question
    assert set(result.plan.constraints.allergens) == {"peanut", "gluten", "tree_nut"}


def test_rc6a_known_plus_unknown_allergy_requires_clarification():
    result = authorize("Order one meal without PEENUTS and SESAME", proposal())
    assert not result.ok


def test_rc8a_model_cannot_enable_history_ranking_on_an_ordinary_request():
    plan = with_constraints(
        plan_constraints={"ranking": "personalized"},
        step_constraints={"ranking": "personalized"},
    )
    result = authorize("Order one meal, choose for me.", plan)
    assert result.ok, result.question
    assert result.plan.constraints.ranking == "relevance"
    assert result.plan.steps[0].action.constraints.ranking == "relevance"


@pytest.mark.parametrize(
    "reference",
    ["my allergy", "my allergen", "my saved allergy", "my known allergy"],
)
def test_rc11a_singular_saved_allergy_reference(reference):
    result = authorize(f"Order a meal without {reference}.", proposal())
    assert result.ok, result.question
    assert result.plan.constraints.allergens == ["tree_nut"]
