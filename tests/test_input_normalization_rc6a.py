"""Canonical input and fail-closed cases shared by REST and MCP."""

import pytest
from pydantic import TypeAdapter, ValidationError

from backend.auth.schemas import AllergenCode, Diet, EvalTokenRequest
from backend.cart.schemas import AddToCartRequest, CartConstraints
from backend.catalogue.categories import MealType
from backend.catalogue.query_normalization import normalize_generic_filters
from backend.catalogue.schemas import SearchFilters, SearchSort
from backend.input_normalization import food_tokens, normalize_cuisine
from backend.policies.constraints import PolicyViolation, build_policy

ALLERGENS = ["peanut", "tree_nut", "dairy", "egg", "soy", "gluten", "shellfish"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" PEENUTS ", "peanut"),
        ("Tree-Nuts", "tree_nut"),
        ("TREENUT", "tree_nut"),
        ("DIARRY", "dairy"),
        ("EgGs", "egg"),
        ("SOY BEANS", "soy"),
        ("GLUTTEN", "gluten"),
        ("SHELFISH", "shellfish"),
        ("ＰＥＡＮＵＴ", "peanut"),
    ],
)
def test_allergen_alias_in_each_input(raw, expected):
    assert TypeAdapter(AllergenCode).validate_python(raw) == expected
    assert SearchFilters(allergens=[raw]).allergens == [expected]
    assert CartConstraints(allergens=[raw, raw]).allergens == [expected]
    profile = EvalTokenRequest(diet="VEGETERIAN", allergens=[raw], city="BANGLORE", budget=500)
    assert profile.allergens == [expected]
    assert profile.diet == "veg"
    assert profile.city == "Bengaluru"


@pytest.mark.parametrize("unknown", ["sesame", "nuts", "fish", "wheat", "xyzzy"])
def test_unknown_allergens_never_dropped(unknown):
    restrictions = CartConstraints(allergens=["PEENUT", unknown])
    assert set(restrictions.allergens) == {"peanut", unknown}
    with pytest.raises(PolicyViolation) as error:
        build_policy(
            city="Mumbai",
            profile_diet="veg",
            profile_allergens=[],
            profile_budget_paise=50000,
            supported_allergens=ALLERGENS,
            requested_allergens=restrictions.allergens,
        )
    assert error.value.code == "UNSUPPORTED_ALLERGEN"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (" VEG ", "veg"),
        ("Vegeterian", "veg"),
        ("JAIN VEGETARIAN", "jain"),
        ("Eggeterian", "eggetarian"),
        ("NON-VEGETARIAN", "nonveg"),
    ],
)
def test_diet_aliases(raw, expected):
    assert TypeAdapter(Diet).validate_python(raw) == expected
    assert CartConstraints(diet=raw).diet == expected


@pytest.mark.parametrize("raw", ["vegan", "unknown", "nonv"])
def test_unknown_diet_not_broadened(raw):
    with pytest.raises(ValidationError):
        CartConstraints(diet=raw)


def test_search_aliases_and_strict_machine_values():
    filters = SearchFilters(
        meal_type="DINNNER",
        sort=" ETA ",
        restaurant_name="  MCP   Test Kitchen  ",
        restaurant_id="r123",
        budget=300,
    )
    assert filters.meal_type == "dinner"
    assert filters.sort == "eta"
    assert filters.restaurant_name == "MCP Test Kitchen"
    assert filters.restaurant_id == "r123"
    assert food_tokens("CHICKEN BIRIYANI") == ["chicken", "biryani"]
    assert food_tokens("egg fried rice") == ["egg", "fried", "rice"]
    assert normalize_cuisine("SOUTH_INDIAN") == "south indian"
    assert normalize_cuisine("CHINEESE") == "chinese"
    assert normalize_cuisine("some unknown cuisine") == "some unknown cuisine"
    assert AddToCartRequest(dish_id="d123").dish_id == "d123"
    with pytest.raises(ValidationError):
        SearchFilters(quantity="2")


def test_schema_still_advertises_canonical_enums():
    assert set(TypeAdapter(Diet).json_schema()["enum"]) == {"veg", "nonveg", "jain", "eggetarian"}
    assert set(TypeAdapter(MealType).json_schema()["enum"]) == {
        "breakfast",
        "lunch",
        "dinner",
        "snack",
        "dessert",
    }
    assert set(TypeAdapter(SearchSort).json_schema()["enum"]) == {
        "relevance",
        "rating",
        "price",
        "eta",
        "nearest",
        "personalized",
    }


def test_generic_phrase_combines_spelling_with_hard_restrictions():
    filters = normalize_generic_filters(
        SearchFilters(
            query="VEGETERIAN DINNNER WITHOUT PEENUTS",
            diet="JAIN",
            allergens=["SOYA"],
            budget=350,
            spice_min=4,
            max_eta_minutes=30,
        )
    )
    assert filters.query is None
    assert filters.meal_type == "dinner"
    assert filters.diet == "jain"
    assert set(filters.allergens) == {"peanut", "soy"}
    assert (filters.budget, filters.spice_min, filters.max_eta_minutes) == (350, 4, 30)


def test_unknown_food_or_unknown_generic_terms_retained():
    filters = normalize_generic_filters(SearchFilters(query="vegetarian dinner without sesame"))
    assert filters.query == "vegetarian dinner without sesame"
    filters = normalize_generic_filters(SearchFilters(dish_query="chicken biriyani"))
    assert filters.dish_query == "chicken biriyani"


def test_policy_normalizes_before_enforcing():
    policy = build_policy(
        city="Mumbai",
        profile_diet="VEGETERIAN",
        profile_allergens=["PEENUT"],
        profile_budget_paise=50000,
        supported_allergens=ALLERGENS,
        requested_allergens=["PEANUTS", "SOYA"],
    )
    assert policy.allowed_veg_types == {"veg"}
    assert policy.excluded_allergens == {"peanut", "soy"}


def test_spice_spelling_sort_alias_and_typed_dessert():
    filters = normalize_generic_filters(SearchFilters(query="VERY SPICEY", sort="FASTEST"))
    assert filters.spice_min == 5
    assert filters.sort == "eta"
    assert filters.query is None
    assert SearchFilters(meal_type="DESERT").meal_type == "dessert"
    assert normalize_generic_filters(SearchFilters(query="desert")).query == "desert"
