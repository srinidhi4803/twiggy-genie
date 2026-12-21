import pytest

from backend.policies.constraints import (
    PolicyViolation,
    build_policy,
    enforce_budget,
    enforce_eta,
    enforce_food_policy,
    requires_additional_approval,
)
from backend.policies.eta import (
    delivery_eta_minutes,
    distance_km,
    travel_minutes,
)


def policy(**overrides):
    arguments = {
        "city": "Hyderabad",
        "profile_diet": "veg",
        "profile_allergens": ["peanut"],
        "profile_budget_paise": 50_000,
        "supported_allergens": ["peanut", "dairy", "egg"],
    }

    arguments.update(overrides)
    return build_policy(**arguments)


@pytest.mark.parametrize(
    "diet, expected",
    [
        ("veg", {"veg"}),
        ("jain", {"veg"}),
        ("eggetarian", {"veg", "egg"}),
        ("nonveg", {"veg", "egg", "nonveg"}),
    ],
)
def test_diet_compatibility(diet, expected):
    assert policy(profile_diet=diet).allowed_veg_types == expected


def test_request_cannot_relax_profile():
    result = policy(
        requested_diet="nonveg",
        requested_budget_paise=80_000,
    )

    assert result.allowed_veg_types == {"veg"}
    assert result.budget_paise == 50_000


def test_request_can_strengthen_restrictions():
    result = policy(
        requested_diet="jain",
        requested_allergens=["dairy"],
        requested_budget_paise=30_000,
    )

    assert result.require_jain
    assert result.excluded_allergens == {"peanut", "dairy"}
    assert result.budget_paise == 30_000


def test_unsupported_allergen_fails_closed():
    with pytest.raises(PolicyViolation) as exc:
        policy(profile_allergens=["sesame"])

    assert exc.value.code == "UNSUPPORTED_ALLERGEN"


@pytest.mark.parametrize(
    "changes, expected_code",
    [
        ({"restaurant_city": "Mumbai"}, "LOCATION_MISMATCH"),
        ({"restaurant_open": False}, "RESTAURANT_CLOSED"),
        ({"veg_type": "nonveg"}, "DIET_CONFLICT"),
        ({"allergens": ["peanut"]}, "ALLERGEN_CONFLICT"),
    ],
)
def test_unsafe_dishes_rejected(changes, expected_code):
    details = {
        "restaurant_city": "Hyderabad",
        "restaurant_open": True,
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": [],
    }

    details.update(changes)

    with pytest.raises(PolicyViolation) as exc:
        enforce_food_policy(policy(), **details)

    assert exc.value.code == expected_code


def test_jain_incompatible_dish_rejected():
    with pytest.raises(PolicyViolation):
        enforce_food_policy(
            policy(profile_diet="jain"),
            restaurant_city="Hyderabad",
            restaurant_open=True,
            veg_type="veg",
            jain_friendly=False,
            allergens=[],
        )


def test_budget_boundary():
    enforce_budget(policy(), 50_000)

    with pytest.raises(PolicyViolation):
        enforce_budget(policy(), 50_001)


def test_eta_boundary():
    effective = policy(max_eta_minutes=30)

    enforce_eta(effective, 30)

    with pytest.raises(PolicyViolation):
        enforce_eta(effective, 31)


def test_high_value_approval_boundary():
    assert not requires_additional_approval(200_000)
    assert requires_additional_approval(200_001)


def test_distance_and_eta():
    assert distance_km(17.4, 78.4, 17.4, 78.4) == 0

    near = travel_minutes(17.4, 78.4, 17.41, 78.4)
    far = travel_minutes(17.4, 78.4, 17.45, 78.4)

    assert far > near

    assert delivery_eta_minutes(15, 17.4, 78.4, 17.41, 78.4) == 15 + near


def test_invalid_coordinates():
    with pytest.raises(ValueError):
        distance_km(100, 78.4, 17.4, 78.4)
