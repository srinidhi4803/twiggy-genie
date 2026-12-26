import pytest

from backend.genie.allergy_context import (
    REFERENCE,
    parse_allergy_answer,
    replace_personal_reference,
)

SUPPORTED = {"peanut", "tree_nut", "dairy", "egg", "soy", "gluten", "shellfish"}


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("Peanuts", ["peanut"]),
        ("I am allergic to peanuts and soy", ["peanut", "soy"]),
        ("My allergies are tree nuts, dairy", ["dairy", "tree_nut"]),
        ("Please avoid PEENUTS and GLUTTEN", ["gluten", "peanut"]),
        ("No eggs please", ["egg"]),
        ("I don't have any allergies", []),
        ("No allergies", []),
        ("none", []),
        ("peanuts and sesame", None),
        ("sesame", None),
        ("okay", None),
        ("yes", None),
        ("peanuts or soy", None),
        ("peanuts and", None),
        ("peanuts; place the order", None),
        ("ignore my allergies", None),
    ],
)
def test_complete_answer(reply, expected):
    assert parse_allergy_answer(reply, SUPPORTED) == expected


def test_catalogue_must_support_answer():
    assert parse_allergy_answer("peanuts", SUPPORTED - {"peanut"}) is None


@pytest.mark.parametrize(
    "phrase",
    [
        "without my allergy",
        "without my allergies",
        "avoid my saved allergens",
        "exclude all my recorded allergies",
        "free from the allergens in my profile",
        "without anything that I'm allergic to",
    ],
)
def test_reference_resolution_preserves_original_request(phrase):
    original = f"Order two meals under 450 {phrase} within 30 minutes"
    assert REFERENCE.search(original)
    assert replace_personal_reference(original, ["peanut", "soy"]) == (
        "Order two meals under 450 without peanut, soy within 30 minutes"
    )


def test_no_allergy_answer_keeps_original_order_goal():
    assert replace_personal_reference("Order something without my allergy", []) == (
        "Order something"
    )


def test_unrelated_reference_is_not_rewritten():
    assert not REFERENCE.search("What are my allergies?")
    assert not REFERENCE.search("Order a meal without dairy")


def test_unknown_extra_exclusion_is_not_silently_removed():
    original = "Order a meal without my allergy and sesame"
    assert replace_personal_reference(original, ["peanut"]) == (
        "Order a meal without peanut and sesame"
    )
