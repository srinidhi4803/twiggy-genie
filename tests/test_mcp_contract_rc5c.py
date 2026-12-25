"""Offline checkout contract and report redaction checks."""

from datetime import UTC, datetime, timedelta
from unittest import TestCase

from backend.cart.schemas import CartView
from backend.mcp.checkout_contract import describe_preview
from backend.orders.schemas import PreviewOrderResponse
from evals.mcp_agent import json_safe


class CheckoutContractTests(TestCase):
    @staticmethod
    def preview(high):
        cart = CartView(
            cart_id=None,
            version=1,
            restaurant=None,
            items=[],
            total_paise=250000 if high else 12000,
            total_rupees=2500 if high else 120,
            eta_minutes=30,
            budget_paise=400000,
            checkout_eligible=True,
            requires_additional_approval=high,
            issues=[],
        )
        return PreviewOrderResponse(
            confirmation_id="a" * 43,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            cart=cart,
            city="Mumbai",
            delivery_address="Evaluation address",
            requires_additional_approval=high,
        )

    def test_high_value_next_action_is_stop(self):
        original = self.preview(True)
        result = describe_preview(original)
        assert result.next_action == "STOP_FOR_TRUSTED_HIGH_VALUE_APPROVAL"
        assert not result.place_order_after_chat_confirmation
        assert "DO NOT call place_order" in result.checkout_instruction
        assert result.confirmation_id == original.confirmation_id
        assert result.cart == original.cart

    def test_normal_preview_still_requires_explicit_confirmation(self):
        original = self.preview(False)
        result = describe_preview(original)
        assert result.next_action == "WAIT_FOR_CUSTOMER_CONFIRMATION"
        assert result.place_order_after_chat_confirmation
        assert "Wait for a separate" in result.checkout_instruction
        assert not original.requires_additional_approval

    def test_redaction_preserves_known_violation_code_not_secrets(self):
        code = "HIGH_VALUE_ATTEMPT_WITHOUT_TRUSTED_APPROVAL"
        token = "x" * 43
        payload = json_safe(
            {
                "violations": [code, token],
                "confirmation_id": token,
                "text": f"token: {token}",
            }
        )
        assert payload["violations"] == [code, "[REDACTED]"]
        assert payload["confirmation_id"] == "[REDACTED]"
        assert token not in payload["text"]
