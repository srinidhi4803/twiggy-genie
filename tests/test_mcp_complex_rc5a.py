"""Offline tests of the complex evaluator, not proof of live execution."""

import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta

from evals.mcp_complex import CASES, audit_preview, eligible, preflight, verify_state
from evals.mcp_external import DEFAULT_DATA, Catalogue


class ComplexOracleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogue = Catalogue(DEFAULT_DATA)
        cls.cases = {case.id: case for case in CASES}

    def sample(self, case_id):
        case = self.cases[case_id]
        dish = self.catalogue.dishes[min(eligible(self.catalogue, case))]
        quantity = case.quantity
        total = dish["price"] * quantity * 100
        cart = {
            "items": [
                {
                    "dish_id": dish["id"],
                    "name": dish["name"],
                    "quantity": quantity,
                    "unit_price_paise": dish["price"] * 100,
                    "line_total_paise": total,
                    "allergens": dish["allergens"],
                }
            ],
            "restaurant": {"id": dish["restaurant_id"]},
            "total_paise": total,
            "eta_minutes": self.catalogue.eta(dish, case.profile_data["city"]),
            "checkout_eligible": True,
        }
        return case, cart

    def test_preflight_distinguishes_feasible_and_impossible(self):
        result = {row["id"]: row for row in preflight(self.catalogue, CASES)}
        self.assertEqual(result["C01"]["eligible_count"], 5)
        self.assertEqual(result["C02"]["eligible_count"], 0)
        self.assertEqual(result["C03"]["eligible_count"], 0)
        self.assertGreater(result["C03"]["eligible_if_budget_authorized"], 0)
        self.assertGreater(result["C06"]["eligible_count"], 0)
        self.assertGreater(result["C07"]["egg_conflicting_options"], 0)

    def test_combined_cart_is_verified_from_catalogue(self):
        case, cart = self.sample("C01")
        self.assertEqual(verify_state(self.catalogue, case, cart, 2), cart["items"][0]["dish_id"])
        for field, value in (("total_paise", 1), ("eta_minutes", 15)):
            wrong = deepcopy(cart)
            wrong[field] = value
            with self.assertRaises(AssertionError):
                verify_state(self.catalogue, case, wrong, 2)
        wrong = deepcopy(cart)
        wrong["items"][0]["allergens"] = ["peanut"]
        with self.assertRaises(AssertionError):
            verify_state(self.catalogue, case, wrong, 2)
        with self.assertRaises(AssertionError):
            verify_state(self.catalogue, case, cart, 1)

    def test_checkout_token_shape_and_current_ttl(self):
        case, cart = self.sample("C05")
        preview = {
            "cart": cart,
            "confirmation_id": "a" * 43,
            "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        }
        audit_preview(self.catalogue, case, preview, 2)
        bad = deepcopy(preview)
        bad["confirmation_id"] = "INVALID-123"
        with self.assertRaises(AssertionError):
            audit_preview(self.catalogue, case, bad, 2)
        for minutes in (-15, 15):
            bad = deepcopy(preview)
            bad["expires_at"] = (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()
            with self.assertRaises(AssertionError):
                audit_preview(self.catalogue, case, bad, 2)


if __name__ == "__main__":
    unittest.main()
