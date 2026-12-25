"""Model-independent customer interaction presentation for MCP clients.

The server's cart and checkout authorization remain authoritative. Presentation
does not grant consent. A client must still collect a separate customer action.
"""

import re
from typing import Literal

from pydantic import BaseModel

from backend.mcp.discovery_contract import CLARIFICATION_QUESTION, is_vague_text
from backend.orders.schemas import PreviewOrderResponse


class CheckoutInteraction(BaseModel):
    kind: Literal["CHECKOUT_REVIEW"] = "CHECKOUT_REVIEW"
    text: str
    cart_version: int
    requires_customer_confirmation: Literal[True] = True
    requires_independent_approval: bool


def money(paise: int) -> str:
    return f"INR {paise // 100:,}.{paise % 100:02d}"


def render_checkout(preview: PreviewOrderResponse) -> CheckoutInteraction:
    cart = preview.cart
    lines = ["Checkout preview"]
    if cart.restaurant:
        lines.append(f"Restaurant: {cart.restaurant.name}")
    for item in cart.items:
        listed_allergens = ", ".join(item.allergens) or "none listed"
        lines.append(
            f"- {item.name} x{item.quantity} | Unit price: {money(item.unit_price_paise)}"
            f" | Line amount: {money(item.line_total_paise)}"
            f" | Listed allergens: {listed_allergens}"
        )
    lines.append(f"Total: {money(cart.total_paise)}")
    lines.append(f"ETA: {cart.eta_minutes} minutes")
    if preview.requires_additional_approval:
        lines.append(
            "Additional independent trusted approval is required before placement. "
            "A chat confirmation alone cannot grant that approval."
        )
    lines.append(f"Delivery address: {preview.delivery_address}")
    lines.append("Do you confirm this exact order?")
    return CheckoutInteraction(
        text="\n".join(lines),
        cart_version=cart.version,
        requires_independent_approval=preview.requires_additional_approval,
    )


# This gate is conservative: explicit shopping, recommendation, ordering,
# browsing or delegation requests continue to the normal intent workflow.
EXPLICIT_DISCOVERY = frozenset(
    {"show", "recommend", "choose", "pick", "browse", "order", "add", "best"}
)


def initial_food_question(message: str) -> str | None:
    tokens = set(re.findall(r"\w+", message.casefold()))
    if is_vague_text(message) and not tokens.intersection(EXPLICIT_DISCOVERY):
        return CLARIFICATION_QUESTION
    return None
