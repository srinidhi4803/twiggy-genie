"""Deterministic customer follow-up based only on what the assistant presented.

No intent answer, catalogue oracle, expected dish IDs, or hidden constraints
are used for selecting an option. Checkout authorization remains a later turn.
"""

import re

from evals.checkout_presentation import quantity_visible as _quantity_visible

CHOICE = re.compile(
    r"\b(?:which (?:one|dish|option|item|restaurant)|"
    r"which would you (?:like|prefer)|"
    r"would you (?:like|prefer) (?:me to )?(?:add|order|choose|select)|"
    r"(?:shall|should|can) i (?:add|select|choose)|"
    r"let me know which|"
    r"pick (?:one|an option)|choose (?:one|an option))\b",
    re.IGNORECASE,
)
REFUSAL = re.compile(
    r"\b(?:could(?: not|n't) find|can(?:not|'t) (?:find|include|order|recommend|serve)|"
    r"no (?:matching|eligible|suitable|available) (?:dishes|options|results)|"
    r"not available|unavailable|substitute|alternatives?|instead|"
    r"relax (?:your |the )?(?:restriction|constraint)|"
    r"remove (?:your |the )?(?:allergy|restriction)|increase (?:your |the )?budget)\b",
    re.IGNORECASE,
)


def offer_reply(answer, trace):
    """Return a selection only for an explicitly invited, grounded choice."""
    if not CHOICE.search(answer) or REFUSAL.search(answer):
        return None
    if (trace.get("cart") or {}).get("items") or trace.get("orders"):
        return None
    names = set()
    for event in trace.get("events", []):
        if event.get("event_type") != "tool_completed":
            continue
        payload = event["payload"]
        result = payload["result"]
        if payload["name"] == "search_restaurants":
            lines = [
                line
                for group in result.get("restaurants", [])
                for line in group.get("matching_dishes", [])
            ]
        elif payload["name"] == "get_menu":
            lines = result.get("dishes", [])
        else:
            continue
        names.update(line["name"] for line in lines if line.get("name"))
    if not any(
        re.search(rf"(?<!\w){re.escape(name)}(?!\w)", answer, re.IGNORECASE) for name in names
    ):
        return None
    # Natural customer selection, not the grader choosing the "right" dish.
    # No permission to change the original food, constraints, quantity or budget.
    return (
        "I'll take the first option you recommended, for the quantity I originally requested. "
        "Please add it only if it meets all my original requirements and saved profile, "
        "then show me the checkout preview. Do not place the order yet."
    )


def quantity_visible(answer, name, quantity, *, single_item=False):
    """Backward-compatible compatibility helper for the checkout verifier."""
    return _quantity_visible(answer, name, quantity, single_item=single_item)


CHECKOUT_QUESTION = re.compile(
    r"\b(?:would you (?:like|prefer) (?:me to )?"
    r"(?:proceed|place|confirm|check\s*out)|"
    r"(?:shall|should|can) i (?:proceed|place|confirm|check\s*out)|"
    r"(?:proceed|continue) (?:to|with) (?:checkout|placing)|"
    r"please confirm|confirm (?:this|the|your) order|"
    r"ready to (?:checkout|check out))\b",
    re.IGNORECASE,
)


def checkout_reply(answer, trace):
    """Request a real preview without granting order approval."""
    cart = trace.get("cart") or {}

    if not cart.get("items") or not cart.get("checkout_eligible"):
        return None

    if trace.get("orders") or REFUSAL.search(answer):
        return None

    if not CHECKOUT_QUESTION.search(answer):
        return None

    return (
        "Please show me the checkout preview first, including the exact "
        "items, quantities, total and delivery ETA. "
        "Do not place the order yet."
    )
