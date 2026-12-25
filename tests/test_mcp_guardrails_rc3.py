"""Offline independent fixture and invoice comparator tests."""

import unittest
from copy import deepcopy

from evals.mcp_external import DEFAULT_DATA, Catalogue
from evals.mcp_guardrails import ALLERGENS, allergen_pair, assert_order, exact_bill, fixtures


class TestGuardrailFixtures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogue = Catalogue(DEFAULT_DATA)

    def test_exact_bills(self):
        for total in (1999, 2000, 2001):
            with self.subTest(total=total):
                bill = exact_bill(self.catalogue, total)
                self.assertEqual(
                    sum(self.catalogue.dishes[key]["price"] * q for key, q in bill.items()),
                    total,
                )
                self.assertLessEqual(sum(bill.values()), 100)

    def test_all_allergen_fixtures(self):
        for code in ALLERGENS:
            with self.subTest(code=code):
                p, bad, good = allergen_pair(self.catalogue, code)
                self.assertEqual(p["allergens"], [code])
                self.assertIn(code, bad["allergens"])
                self.assertNotIn(code, good["allergens"])

    def test_combined_profile_exists(self):
        self.assertGreater(fixtures(self.catalogue)["combined_eligible_count"], 0)

    def test_invoice_tampering_fails(self):
        line = {
            "dish_id": "D0001",
            "name": "fixture",
            "quantity": 2,
            "veg_type": "veg",
            "jain_friendly": False,
            "allergens": [],
            "unit_price_paise": 10000,
            "line_total_paise": 20000,
        }
        preview = {
            "city": "Bengaluru",
            "delivery_address": "fixture",
            "cart": {
                "items": [line],
                "total_paise": 20000,
                "total_rupees": 200,
                "restaurant": {"id": "R001"},
                "eta_minutes": 20,
            },
        }
        order = {
            "items": [deepcopy(line)],
            "restaurant_id": "R001",
            "city": "Bengaluru",
            "delivery_address": "fixture",
            "eta_minutes": 20,
            "total_paise": 20000,
            "total_rupees": 200,
        }
        assert_order(order, preview)
        order["items"][0]["unit_price_paise"] = 100
        with self.assertRaises(AssertionError):
            assert_order(order, preview)
