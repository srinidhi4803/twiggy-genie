from types import SimpleNamespace

import pytest

from backend.auth.schemas import ProfileConstraints
from backend.cart.schemas import CartConstraints
from backend.genie.budget_workflows import explicit_prompt_budget
from backend.genie.intent_authority import authorize_semantic_plan
from backend.genie.intent_compiler import compile_customer_intent, generic_price_discovery
from backend.genie.intents import IntentPlan
from backend.genie.plan_actions import compile_discovery
from backend.genie.plan_state import IntentExecution
from backend.genie.price_constraints import price_comparisons
from backend.mcp.discovery_contract import has_selection_basis

PROFILE = ProfileConstraints(city="Bengaluru", diet="veg", allergens=["peanut"], budget=500)
ALLERGENS = {"peanut", "dairy", "tree_nut", "soy", "egg", "gluten", "shellfish"}


@pytest.mark.parametrize(("message", "expected"), [
    ("exactly 600 rupees", {"min_total_paise": 60000, "max_total_paise": 60000}),
    ("exactly ₹272.50", {"min_total_paise": 27250, "max_total_paise": 27250}),
    ("Rs. 272 exactly", {"min_total_paise": 27200, "max_total_paise": 27200}),
    ("between ₹200 and ₹300", {"min_total_paise": 20000, "max_total_paise": 30000}),
    ("from 200 to 300 rupees", {"min_total_paise": 20000, "max_total_paise": 30000}),
    ("around ₹300", {"min_total_paise": 27000, "max_total_paise": 33000}),
    ("more than ₹300", {"min_total_paise": 30001}),
    ("no less than ₹300", {"min_total_paise": 30000}),
    ("under ₹300", {"max_total_paise": 29999}),
    ("at most ₹300", {"max_total_paise": 30000}),
    ("exactly ₹272 each", {"min_unit_paise": 27200, "max_unit_paise": 27200}),
    ("between 100 and 200 rupees per item", {"min_unit_paise": 10000, "max_unit_paise": 20000}),
    ("within 30 minutes", {}),
    ("exactly four stars", {}),
    ("order exactly 2 portions", {}),
])
def test_parse_comparisons(message, expected):
    assert price_comparisons(message)[0] == expected


@pytest.mark.parametrize("message", ["not exactly ₹300", "between ₹300 and ₹100", "exactly ₹0"])
def test_invalid_comparisons_fail_closed(message):
    with pytest.raises(ValueError):
        price_comparisons(message)


@pytest.mark.parametrize("message", [
    "Find something for exactly 272 rupees",
    "Show me food for precisely ₹272",
    "Suggest something for Rs. 272 exactly",
])
def test_price_only_browse_without_model(message):
    auth = generic_price_discovery(message, PROFILE, None, ALLERGENS)
    assert auth and auth.ok
    assert len(auth.plan.steps) == 1
    assert auth.plan.steps[0].action.kind == "discovery.search"
    filters = compile_discovery(IntentExecution(plan=auth.plan))
    assert filters.min_total_paise == filters.max_total_paise == 27200
    assert filters.budget == 500
    assert filters.diet == "veg" and filters.allergens == ["peanut"]
    assert has_selection_basis(filters)


def test_price_target_does_not_grant_budget_or_drop_previous_constraints():
    message = "Find something for exactly 600 rupees"
    auth = generic_price_discovery(
        message, PROFILE, CartConstraints(budget=300, allergens=["dairy"]), ALLERGENS
    )
    assert auth.ok
    assert auth.plan.constraints.budget == 300
    assert auth.plan.constraints.min_total_paise == 60000
    assert set(auth.plan.constraints.allergens) == {"dairy", "peanut"}
    assert explicit_prompt_budget(message) is None
    assert generic_price_discovery(
        "Order something for exactly 600 rupees", PROFILE, None, ALLERGENS
    ) is None


def test_price_and_quantity_are_separate_slots():
    auth = generic_price_discovery(
        "Find something for exactly 544 rupees for two", PROFILE, None, ALLERGENS
    )
    assert auth.ok
    filters = compile_discovery(IntentExecution(plan=auth.plan))
    assert filters.quantity == 2
    assert filters.min_total_paise == 54400


def test_semantic_model_price_as_budget_is_reconstructed_not_authorized():
    goal = SimpleNamespace(
        goal="prepare_order",
        food=SimpleNamespace(
            query="dosa", cuisine=None, restaurant_name=None,
            quantity=2, spice_preference=None,
        ),
        constraints=SimpleNamespace(budget=544, max_price=272,
                                    max_eta_minutes=None, min_rating=None),
        quantity=2,
    )
    auth = compile_customer_intent(
        "Order 2 dosa for exactly 544 rupees",
        SimpleNamespace(goals=[goal]), PROFILE, None, ALLERGENS
    )
    assert auth.ok, auth.question
    assert auth.plan.constraints.budget == 500
    assert auth.plan.constraints.min_total_paise == 54400
    assert auth.plan.constraints.max_total_paise == 54400
    assert auth.plan.steps[1].action.quantity == 2
    assert auth.plan.steps[-1].action.kind == "checkout.preview"
    assert explicit_prompt_budget("Order 2 dosa for exactly 544 rupees") is None


def test_untrusted_comparison_fields_are_discarded():
    proposed = IntentPlan.model_validate({
        "constraints": {"min_total_paise": 10000, "max_unit_paise": 10000},
        "steps": [{"id": "find", "action": {
            "kind": "discovery.search",
            "constraints": {"min_unit_paise": 10000},
        }}],
    })
    auth = authorize_semantic_plan("Find food", proposed, PROFILE, None, ALLERGENS)
    assert auth.ok
    filters = compile_discovery(IntentExecution(plan=auth.plan))
    assert filters.min_total_paise is None
    assert filters.max_unit_paise is None
    assert filters.min_unit_paise is None
