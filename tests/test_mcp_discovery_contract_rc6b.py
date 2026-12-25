"""Tests of the deterministic discovery contract, without any model calls."""

from unittest import TestCase

from backend.catalogue.schemas import SearchFilters, SearchResult
from backend.mcp.discovery_contract import (
    CLARIFICATION_QUESTION,
    describe_discovery,
    has_selection_basis,
)


def result(count=2):
    return SearchResult(
        restaurants=[],
        matching_restaurant_count=1 if count else 0,
        matching_dish_count=count,
        budget_paise=50000,
    )


class DiscoveryContractTests(TestCase):
    def test_profile_only_is_not_a_food_preference(self):
        filters = SearchFilters(
            diet="veg",
            allergens=["peanut"],
            budget=500,
            sort="rating",
            limit=3,
            dishes_per_restaurant=2,
        )
        match = result()
        described = describe_discovery(match, filters)
        self.assertEqual(described.next_action, "ASK_FOOD_PREFERENCE")
        self.assertEqual(described.clarification_question, CLARIFICATION_QUESTION)
        self.assertEqual(described.clarification_question.count("?"), 1)
        self.assertEqual(SearchResult.model_validate(described.model_dump()), match)

    def test_explicit_browse_and_delegation_preserve_broad_discovery(self):
        for mode in ("browse", "delegated"):
            with self.subTest(mode=mode):
                response = describe_discovery(result(), SearchFilters(budget=500), mode)
                self.assertEqual(response.next_action, "PRESENT_MATCHES")
                self.assertIsNone(response.clarification_question)

    def test_specific_preferences_are_not_vague(self):
        for kwargs in (
            {"dish_query": "chicken biriyani"},
            {"meal_type": "DINNNER"},
            {"query": "very spicy"},
            {"spice_min": 0},
            {"max_eta_minutes": 30},
            {"max_price": 100},
            {"restaurant_id": "R007"},
            {"restaurant_name": "Sweet Corner"},
            {"cuisine": "Chinese"},
            {"min_rating": 4},
            {"min_dish_rating": 4},
        ):
            with self.subTest(kwargs=kwargs):
                filters = SearchFilters(**kwargs)
                self.assertTrue(has_selection_basis(filters))
                response = describe_discovery(result(), filters)
                self.assertEqual(response.next_action, "PRESENT_MATCHES")

    def test_quantity_without_food_is_not_selection(self):
        response = describe_discovery(result(), SearchFilters(quantity=2))
        self.assertEqual(response.next_action, "ASK_FOOD_PREFERENCE")

    def test_vague_text_not_mistaken_for_a_food_preference(self):
        for text in ("Something tasty please", "some delicious food", "good meal", "VEGETARIAN"):
            with self.subTest(text=text):
                filters = SearchFilters(query=text)
                self.assertFalse(has_selection_basis(filters))
                response = describe_discovery(result(), filters)
                self.assertEqual(response.next_action, "ASK_FOOD_PREFERENCE")

    def test_vague_literal_with_no_results_still_requests_clarification(self):
        response = describe_discovery(result(0), SearchFilters(query="anything nice"))
        self.assertEqual(response.next_action, "ASK_FOOD_PREFERENCE")

    def test_named_unavailable_or_impossible_food_preserves_no_match(self):
        for kwargs in ({"dish_query": "unavailable food"}, {"max_eta_minutes": 1}, {}):
            with self.subTest(kwargs=kwargs):
                response = describe_discovery(result(0), SearchFilters(**kwargs))
                self.assertEqual(response.next_action, "NO_ELIGIBLE_MATCHES")
                self.assertEqual(response.matching_dish_count, 0)
