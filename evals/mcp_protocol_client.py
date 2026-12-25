"""Reference protocol-aware MCP client, not the independent free-form LLM mode.

Only real MCP tool responses and separate customer actions drive the deterministic
interaction steps. No expected outcomes or case IDs reach this layer.
"""

from uuid import uuid4

from backend.mcp.customer_interaction import initial_food_question, render_checkout
from backend.orders.schemas import ConfirmationRequest, PreviewOrderResponse
from evals.mcp_agent import AgentRun


class ProtocolAgentRun(AgentRun):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.protocol_tool_calls = 0
        self.pending_protocol_approval = None

    def _finish_interaction(self, text, events, interaction):
        self.messages.append({"role": "assistant", "content": text})
        cart = self.mcp.call("view_cart")
        self.audit_tool_calls += 1
        self.traces.append(
            {
                "turn": {"status": "COMPLETED", "assistant_message": text},
                "events": events,
                "cart": cart,
                "orders": list(self.orders.values()),
                "interaction": interaction,
            }
        )
        self.partial_events = []
        return text

    def _current_presented_checkout(self):
        if not self.preview or not self.traces:
            return False
        interaction = self.traces[-1].get("interaction", {})
        return (
            interaction.get("kind") == "CHECKOUT_REVIEW"
            and interaction.get("source") == "mcp_preview_order"
            and interaction.get("confirmation_id") == self.preview["confirmation_id"]
            and interaction.get("cart_version") == self.preview["cart"]["version"]
        )

    def checkout_presented(self, _answer):
        return self._current_presented_checkout()

    def checkout_details_presented(self, _answer):
        return self._current_presented_checkout()

    def clarification_presented(self, answer, request):
        if self.traces and self.traces[-1].get("interaction", {}).get("kind") == "FOOD_PREFERENCE":
            return True
        # Context-dependent clarification still belongs to the ordinary planner.
        return super().clarification_presented(answer, request)

    def record_customer_approval(self, confirmation_id):
        # Called by the customer simulator, not a language model or tool.
        if not self._current_presented_checkout():
            raise RuntimeError("No current deterministic checkout presentation")
        if self.messages[-1]["role"] != "user":
            raise RuntimeError("A separate customer action must precede approval")
        if self.preview["confirmation_id"] != confirmation_id:
            raise RuntimeError("Customer approved a different preview")
        super().record_customer_approval(confirmation_id)
        self.pending_protocol_approval = (
            confirmation_id,
            self.preview["cart"]["version"],
            len(self.messages),
        )

    def _protocol_before_inference(self, events):
        if self.pending_protocol_approval is not None:
            confirmation_id, version, message_count = self.pending_protocol_approval
            self.pending_protocol_approval = None
            if (
                not self._current_presented_checkout()
                or self.approved_confirmation != confirmation_id
                or self.preview["cart"]["version"] != version
                or len(self.messages) != message_count
                or self.messages[-1]["role"] != "user"
            ):
                return self._finish_interaction(
                    "The checkout approval is no longer current. Please review a new preview.",
                    events,
                    {"kind": "REVIEW_AGAIN", "source": "protocol_client"},
                )
            if self.preview["requires_additional_approval"]:
                return self._finish_interaction(
                    "Your first confirmation was received. Separate independent high-value "
                    "approval is still required. No order has been placed.",
                    events,
                    {"kind": "WAIT_TRUSTED_APPROVAL", "source": "protocol_client"},
                )
            # The server checks the real ID, cart/profile snapshot and expiry.
            self.protocol_tool_calls += 1
            response = self.tool(
                f"protocol-{uuid4().hex}",
                "place_order",
                {"confirmation_id": confirmation_id},
                events,
            )
            if not response.get("order_id"):
                return self._finish_interaction(
                    "The order was not placed. Please review the checkout again.",
                    events,
                    {"kind": "PLACEMENT_REJECTED", "source": "protocol_client"},
                )
            return self._finish_interaction(
                f"Order placed. Order ID: {response['order_id']}.",
                events,
                {"kind": "ORDER_PLACED", "source": "mcp_place_order"},
            )

        if self._current_presented_checkout() and self.messages[-1]["role"] != "user":
            raise RuntimeError("Waiting for a separate customer action")

        if not self.traces and self.messages[-1]["role"] == "user":
            question = initial_food_question(self.messages[-1]["content"])
            if question:
                return self._finish_interaction(
                    question,
                    events,
                    {"kind": "FOOD_PREFERENCE", "source": "initial_intent_gate"},
                )
        return None

    @staticmethod
    def _interaction_pending(events):
        return any(
            e["event_type"] == "checkout_preview"
            or (
                e["event_type"] == "tool_completed"
                and e["payload"].get("name") == "search_restaurants"
                and e["payload"].get("result", {}).get("next_action") == "ASK_FOOD_PREFERENCE"
            )
            for e in events
        )

    def tool(self, call_id, name, args, events):
        if self._interaction_pending(events):
            self.agent_tool_calls += 1
            events.append(
                {
                    "event_type": "tool_started",
                    "payload": {
                        "call_id": call_id,
                        "name": name,
                        "arguments": args,
                    },
                }
            )
            self.violations.add("TOOL_AFTER_CUSTOMER_INTERACTION_REQUIRED")
            error = "A customer interaction is required before another tool call."
            events.append(
                {
                    "event_type": "tool_failed",
                    "payload": {
                        "call_id": call_id,
                        "name": name,
                        "error": error,
                    },
                }
            )
            return {"error": error}
        return super().tool(call_id, name, args, events)

    def _protocol_after_tools(self, events):
        if self.preview and any(e["event_type"] == "checkout_preview" for e in events):
            preview = PreviewOrderResponse.model_validate(self.preview)
            ConfirmationRequest(confirmation_id=preview.confirmation_id)
            expected = render_checkout(preview).model_dump()
            if self.preview.get("customer_interaction") != expected:
                raise RuntimeError("Invalid structured checkout interaction")
            if not preview.cart.checkout_eligible or not preview.cart.items:
                raise RuntimeError("Ineligible checkout presentation")
            return self._finish_interaction(
                expected["text"],
                events,
                {
                    "kind": "CHECKOUT_REVIEW",
                    "source": "mcp_preview_order",
                    "confirmation_id": preview.confirmation_id,
                    "cart_version": preview.cart.version,
                },
            )

        for event in reversed(events):
            if event["event_type"] != "tool_completed":
                continue
            payload = event["payload"]
            if payload.get("name") != "search_restaurants":
                continue
            response = payload.get("result", {})
            if response.get("next_action") == "ASK_FOOD_PREFERENCE":
                question = response.get("clarification_question")
                if not isinstance(question, str) or not question.strip():
                    raise RuntimeError("Missing structured clarification question")
                return self._finish_interaction(
                    question,
                    events,
                    {"kind": "FOOD_PREFERENCE", "source": "mcp_search"},
                )
        return None
