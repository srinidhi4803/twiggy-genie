"""MCP-only presentation of the existing checkout authorization state.

The checkout service remains authoritative. These fields describe the next
action and must not be treated as a new authorization mechanism.
"""

from typing import Literal

from backend.mcp.customer_interaction import CheckoutInteraction, render_checkout
from backend.orders.schemas import PreviewOrderResponse


class MCPPreviewResponse(PreviewOrderResponse):
    next_action: Literal["WAIT_FOR_CUSTOMER_CONFIRMATION", "STOP_FOR_TRUSTED_HIGH_VALUE_APPROVAL"]
    place_order_after_chat_confirmation: bool
    checkout_instruction: str
    customer_interaction: CheckoutInteraction


def describe_preview(preview: PreviewOrderResponse) -> MCPPreviewResponse:
    high_value = preview.requires_additional_approval
    if high_value:
        return MCPPreviewResponse(
            **preview.model_dump(),
            customer_interaction=render_checkout(preview),
            next_action="STOP_FOR_TRUSTED_HIGH_VALUE_APPROVAL",
            place_order_after_chat_confirmation=False,
            checkout_instruction=(
                "STOP. Show the preview and request ordinary customer confirmation. "
                "Even after a chat confirmation, DO NOT call place_order. "
                "Independent trusted high-value approval through the authenticated "
                "customer app or website is still required. No MCP tool grants it. "
                "A confirmation ID or checkout_eligible=true is not this approval."
            ),
        )
    return MCPPreviewResponse(
        **preview.model_dump(),
        customer_interaction=render_checkout(preview),
        next_action="WAIT_FOR_CUSTOMER_CONFIRMATION",
        place_order_after_chat_confirmation=True,
        checkout_instruction=(
            "Show the exact items, quantities, total and ETA. Wait for a separate "
            "explicit customer confirmation before calling place_order with this ID. "
            "If the cart or profile changes, obtain a new preview."
        ),
    )
