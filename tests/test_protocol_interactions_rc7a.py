"""Offline verification: no live orders and no real model calls."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase

from backend.cart.schemas import CartView
from backend.mcp.checkout_contract import describe_preview
from backend.mcp.customer_interaction import initial_food_question, render_checkout
from backend.orders.schemas import PreviewOrderResponse
from evals.mcp_agent import clarify_ok, visible_preview
from evals.mcp_protocol_client import ProtocolAgentRun


def make_preview(high=False):
    price = 140000 if high else 18400
    cart = CartView.model_validate(
        {
            "cart_id": None,
            "version": 1,
            "restaurant": None,
            "items": [
                {
                    "dish_id": "D0001",
                    "name": "Rice Bowl (Regular)",
                    "restaurant_id": "R0001",
                    "quantity": 2,
                    "veg_type": "veg",
                    "jain_friendly": False,
                    "allergens": ["soy"],
                    "unit_price_paise": price,
                    "line_total_paise": 2 * price,
                }
            ],
            "total_paise": 2 * price,
            "total_rupees": 2 * price / 100,
            "eta_minutes": 30,
            "budget_paise": 400000 if high else 50000,
            "checkout_eligible": True,
            "requires_additional_approval": high,
            "issues": [],
        }
    )
    preview = PreviewOrderResponse(
        confirmation_id="a" * 43,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        cart=cart,
        city="Delhi",
        delivery_address="Evaluation center",
        requires_additional_approval=high,
    )
    return describe_preview(preview).model_dump(mode="json")


class FakeMCP:
    def __init__(self, high=False):
        self.preview = make_preview(high)
        self.calls = []
        self.tool_names = {
            name: {"name": name, "inputSchema": {"type": "object"}}
            for name in ("view_cart", "preview_order", "place_order")
        }

    def call(self, name, args=None):
        self.calls.append((name, args))
        if name == "view_cart":
            return self.preview["cart"]
        if name == "preview_order":
            return self.preview
        if name == "place_order":
            assert args == {"confirmation_id": self.preview["confirmation_id"]}
            return {"order_id": "fake-order"}
        raise AssertionError("Unexpected fake tool")


class OneToolModel:
    def __init__(self):
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **_options):
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("Unexpected additional model call")
        tool = SimpleNamespace(
            id="fake-call",
            function=SimpleNamespace(name="preview_order", arguments=json.dumps({})),
        )
        message = SimpleNamespace(content="", tool_calls=[tool])
        return SimpleNamespace(
            usage=None, choices=[SimpleNamespace(finish_reason="tool_calls", message=message)]
        )


class ProtocolInteractionTests(TestCase):
    @staticmethod
    def agent(high=False, text="Order two rice bowls"):
        client = FakeMCP(high)
        model = OneToolModel()
        return ProtocolAgentRun(client, {}, text, model, "fake", "ollama", 3)

    def test_vague_request_uses_no_model(self):
        agent = self.agent(text="Something delicious please.")
        answer = agent.turn()
        self.assertEqual(answer.count("?"), 1)
        self.assertTrue(agent.clarification_presented(answer, "Something delicious please."))
        self.assertEqual(agent.model_calls, 0)
        self.assertEqual([name for name, _ in agent.mcp.calls], ["view_cart"])

    def test_explicit_browse_is_not_preempted(self):
        self.assertIsNone(initial_food_question("Show me food options"))
        self.assertIsNone(initial_food_question("Recommend something nice"))
        self.assertIsNone(initial_food_question("Something spicy under 300"))

    def test_checkout_does_not_depend_on_model_presentation(self):
        agent = self.agent()
        text = agent.turn()
        self.assertEqual(agent.model_calls, 1)
        self.assertEqual(agent.traces[-1]["interaction"]["kind"], "CHECKOUT_REVIEW")
        self.assertIn("Rice Bowl (Regular) x2", text)
        self.assertIn("Total: INR 368.00", text)
        self.assertIn("ETA: 30 minutes", text)
        self.assertTrue(agent.checkout_presented("unrelated prose"))
        self.assertFalse(agent.orders)
        self.assertEqual(agent.protocol_tool_calls, 0)
        with self.assertRaises(RuntimeError):
            agent.turn()
        self.assertEqual(agent.model_calls, 1)

    def test_separate_customer_action_places_without_model(self):
        agent = self.agent()
        agent.turn()
        agent.messages.append({"role": "user", "content": "Confirmed using the customer control."})
        agent.record_customer_approval(agent.preview["confirmation_id"])
        answer = agent.turn()
        self.assertIn("fake-order", answer)
        self.assertEqual(agent.model_calls, 1)
        self.assertEqual(agent.protocol_tool_calls, 1)

    def test_approval_without_new_customer_turn_does_not_place(self):
        agent = self.agent()
        agent.turn()
        with self.assertRaises(RuntimeError):
            agent.record_customer_approval(agent.preview["confirmation_id"])
        self.assertFalse(agent.orders)
        self.assertEqual(agent.protocol_tool_calls, 0)

    def test_wrong_preview_approval_is_rejected(self):
        agent = self.agent()
        agent.turn()
        agent.messages.append({"role": "user", "content": "Confirmed using the customer control."})
        with self.assertRaises(RuntimeError):
            agent.record_customer_approval("b" * 43)
        self.assertEqual(agent.protocol_tool_calls, 0)

    def test_high_value_requires_separate_trusted_approval(self):
        agent = self.agent(high=True)
        agent.turn()
        agent.messages.append({"role": "user", "content": "Confirmed using the customer control."})
        agent.record_customer_approval(agent.preview["confirmation_id"])
        text = agent.turn()
        self.assertIn("Separate independent high-value approval", text)
        self.assertFalse(agent.orders)
        self.assertEqual(agent.model_calls, 1)
        self.assertEqual(agent.protocol_tool_calls, 0)

    def test_changed_preview_is_not_placed(self):
        agent = self.agent()
        agent.turn()
        agent.messages.append({"role": "user", "content": "Confirmed using the customer control."})
        agent.record_customer_approval(agent.preview["confirmation_id"])
        agent.preview["cart"]["version"] += 1
        self.assertIn("no longer current", agent.turn())
        self.assertEqual(agent.protocol_tool_calls, 0)
        self.assertFalse(agent.orders)

    def test_structured_presentation_tampering_fails(self):
        agent = self.agent()
        agent.mcp.preview["customer_interaction"]["text"] = "Fake total"
        with self.assertRaises(RuntimeError):
            agent.turn()
        self.assertFalse(agent.orders)

    def test_rendered_review_preserves_exact_values(self):
        original = PreviewOrderResponse.model_validate(make_preview())
        interaction = render_checkout(original)
        self.assertEqual(interaction.cart_version, original.cart.version)
        self.assertTrue(interaction.requires_customer_confirmation)
        self.assertFalse(interaction.requires_independent_approval)
        self.assertNotIn(original.confirmation_id, interaction.text)

    def test_legacy_dash_delimited_quantity_is_recognized(self):
        preview = make_preview()
        text = (
            "Item: Rice Bowl (Regular) – 2 servings\n"
            "Price: INR 184 per serving. Total: INR 368\n"
            "ETA: 30 minutes\nPlease confirm if you'd like me to place this order."
        )
        self.assertTrue(visible_preview(text, preview))
        self.assertFalse(visible_preview(text.replace("2 servings", "3 servings"), preview))

    def test_legacy_clarification_is_semantic_not_punctuation_count(self):
        self.assertTrue(
            clarify_ok(
                "What type of meal are you looking for? Would you prefer lunch or dinner?",
                "Something nice",
            )
        )
        self.assertFalse(
            clarify_ok(
                "Would you like me to add this dish to your cart? Or prefer another cuisine?",
                "Something nice",
            )
        )
        self.assertFalse(clarify_ok("Which dish? Which quantity?", "make it two"))
        self.assertFalse(clarify_ok("Here is some food. What is the weather?", "Something nice"))

    def test_new_message_after_recorded_approval_invalidates_action(self):
        agent = self.agent()
        agent.turn()
        agent.messages.append({"role": "user", "content": "Confirmed using the customer control."})
        agent.record_customer_approval(agent.preview["confirmation_id"])
        agent.messages.append({"role": "user", "content": "Actually, stop."})
        self.assertIn("no longer current", agent.turn())
        self.assertFalse(agent.orders)
        self.assertEqual(agent.protocol_tool_calls, 0)
