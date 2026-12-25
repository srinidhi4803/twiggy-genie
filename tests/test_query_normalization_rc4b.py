"""Tests of generic phrase parsing and real search/menu parity."""

import pytest

from backend.catalogue.query_normalization import normalize_generic_filters
from backend.catalogue.schemas import SearchFilters


@pytest.mark.parametrize("field", ["query", "dish_query"])
@pytest.mark.parametrize(
    ("phrase", "meal", "diet", "allergens", "spice"),
    [
        ("spicy vegetarian food", None, "veg", [], 4),
        ("spicy veg", None, "veg", [], 4),
        ("spicy", None, None, [], 4),
        ("vegetarian dinner without dairy", "dinner", "veg", ["dairy"], None),
        ("vegetarian dinner no dairy", "dinner", "veg", ["dairy"], None),
        ("dinner", "dinner", None, [], None),
        ("jain food gluten-free", None, "jain", ["gluten"], None),
        ("dessert without tree nuts", "dessert", None, ["tree_nut"], None),
        ("very spicy food no peanuts", None, None, ["peanut"], 5),
        ("after dinner dessert", "dessert", None, [], None),
    ],
)
def test_generic_phrases(field, phrase, meal, diet, allergens, spice):
    original = SearchFilters(**{field: phrase}, budget=350, quantity=2, max_eta_minutes=30)
    result = normalize_generic_filters(original)
    assert result.meal_type == meal
    assert result.diet == diet
    assert result.allergens == allergens
    assert result.spice_min == spice
    assert result.budget == 350
    assert result.quantity == 2
    assert result.max_eta_minutes == 30
    assert getattr(result, field) is None
    assert getattr(original, field) == phrase


@pytest.mark.parametrize(
    "phrase",
    [
        "chicken biryani",
        "egg fried rice",
        "Spice House 7",
        "spicy paneer biryani",
        "vegetarian dinner without paneer",
        "no spicy food",
        "non-veg",
        "unknown dessert",
        "peanut chikki",
        "dinner but not rice",
        "vegan dinner",
        "dinner under 350",
        "food",
    ],
)
def test_named_or_unsupported_query_unchanged(phrase):
    for field in ("query", "dish_query"):
        original = SearchFilters(**{field: phrase})
        assert normalize_generic_filters(original) == original


def test_tighten_never_relax_and_preserve_named_food():
    original = SearchFilters(
        query="spicy vegetarian food no dairy",
        dish_query="paneer biryani",
        diet="jain",
        allergens=["peanut"],
        spice_min=3,
        spice_max=5,
        budget=200,
        restaurant_name="Test Kitchen",
        respect_cart=True,
    )
    result = normalize_generic_filters(original)
    assert result.query is None
    assert result.dish_query == "paneer biryani"
    assert result.diet == "jain"
    assert result.allergens == ["dairy", "peanut"]
    assert result.spice_min == 4
    assert result.spice_max == 5
    assert result.budget == 200
    assert result.restaurant_name == "Test Kitchen"
    assert result.respect_cart


def test_conflicting_category_does_not_disappear():
    original = SearchFilters(dish_query="dinner", meal_type="breakfast")
    assert normalize_generic_filters(original) == original


def test_conflicting_spice_filters_not_relaxed():
    result = normalize_generic_filters(SearchFilters(query="spicy", spice_max=2))
    assert result.spice_min == 4
    assert result.spice_max == 2


def test_explicit_spice_range_remains_valid_without_generic_query():
    original = SearchFilters(spice_min=1, spice_max=2)
    assert normalize_generic_filters(original) == original
