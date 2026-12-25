from types import SimpleNamespace

import pytest

from backend.auth.schemas import ProfileConstraints
from backend.genie.intent_compiler import (
    compile_customer_intent,
    normalize_query,
)

ALLERGENS = {"dairy", "gluten", "peanut", "tree_nut", "egg", "soy", "shellfish"}


@pytest.mark.parametrize(
    "query",
    [
        "vegetarian dinner without dairy",
        "dairy-free dinner options",
        "dinner without dairy and gluten",
        "vegetarian dinner under 350",
        "jain lunch without gluten",
        "dessert without tree nuts",
    ],
)
def test_generic_meal_constraints_are_not_literal_dish_names(query):
    food = SimpleNamespace(query=query, cuisine=None)
    assert normalize_query(food, allergen_codes=ALLERGENS) is None


@pytest.mark.parametrize(
    "query",
    [
        "paneer biryani",
        "chicken biryani",
        "paneer biryani without dairy",
        "egg fried rice",
        "dinner without paneer",
    ],
)
def test_specific_food_information_is_preserved(query):
    food = SimpleNamespace(query=query, cuisine=None)
    assert normalize_query(food, allergen_codes=ALLERGENS) == query


def test_dinner_compiles_to_structured_constraints():
    profile = ProfileConstraints(
        city="Bengaluru",
        diet="veg",
        allergens=["tree_nut"],
        budget=500,
    )

    goal = SimpleNamespace(
        goal="discover_food",
        food=SimpleNamespace(
            query="vegetarian dinner without dairy",
            cuisine=None,
            restaurant_name=None,
            quantity=1,
            spice_preference=None,
        ),
        constraints=SimpleNamespace(
            budget=None,
            max_price=None,
            max_eta_minutes=None,
            min_rating=None,
        ),
        quantity=None,
    )

    result = compile_customer_intent(
        "a vegetarian dinner without dairy under 350",
        SimpleNamespace(goals=[goal]),
        profile,
        None,
        ALLERGENS,
    )

    assert result.ok, result.question

    action = result.plan.steps[0].action

    assert action.meal_type == "dinner"
    assert action.query is None
    assert result.plan.constraints.budget == 350
    assert result.plan.constraints.diet == "veg"
    assert set(result.plan.constraints.allergens) == {"tree_nut", "dairy"}
    assert len(result.plan.steps) == 1
