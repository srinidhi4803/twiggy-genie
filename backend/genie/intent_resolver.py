import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from backend.cart.schemas import CartView
from backend.genie.intents import IntentPlan
from backend.genie.plan_state import (
    ChoiceReply,
    IntentExecution,
    PlanTransitionError,
    selected_add_execution,
)
from backend.genie.schemas import ConversationContext, TurnRequest

ResolutionRoute = Literal[
    "PLAN",
    "PENDING_CHOICE",
    "SELECTED_ADD",
    "RELATIVE_SWAP",
    "TRUSTED_CHECKOUT",
    "SEMANTIC",
    "BLOCKED",
]


@dataclass(frozen=True)
class IntentResolution:
    route: ResolutionRoute
    reason: str
    plan: IntentPlan | None = None
    choice: ChoiceReply | None = None
    execution: IntentExecution | None = None
    target_dish_id: str | None = None


# These are whole-message interactions, not keyword triggers.
SIMPLE_ACTIONS = {
    "cart": "cart.view",
    "my cart": "cart.view",
    "show cart": "cart.view",
    "show my cart": "cart.view",
    "show me my cart": "cart.view",
    "view cart": "cart.view",
    "clear cart": "cart.clear",
    "clear my cart": "cart.clear",
    "empty my cart": "cart.clear",
    "checkout": "checkout.preview",
    "review checkout": "checkout.preview",
    "preview order": "checkout.preview",
    "preview my order": "checkout.preview",
    "review my order": "checkout.preview",
    "my orders": "orders.history",
    "show my orders": "orders.history",
    "order history": "orders.history",
    "show order history": "orders.history",
    "my preferences": "preferences.view",
    "show my preferences": "preferences.view",
    "help": "conversation.help",
    "what can you do": "conversation.help",
}


ORDER_ACTIONS = {
    "track my order": "orders.track",
    "track my last order": "orders.track",
    "where is my order": "orders.track",
    "cancel my order": "orders.cancel",
    "please cancel my order": "orders.cancel",
    "cancel the order": "orders.cancel",
    "cancel my last order": "orders.cancel",
    "reorder my last order": "orders.reorder",
}


ORDER_ID_PATTERN = re.compile(
    r"(?:please )?(track|cancel) order "
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{12})"
)


CONSENT_MESSAGES = {
    "yes",
    "no",
    "confirm",
    "confirm order",
    "confirm my order",
    "place order",
    "place my order",
    "decline",
    "cancel checkout",
}


NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
            "thirteen",
            "fourteen",
            "fifteen",
            "sixteen",
            "seventeen",
            "eighteen",
            "nineteen",
            "twenty",
        ]
    )
}


ORDINAL_WORDS = {
    word: number
    for number, word in enumerate(
        [
            "first",
            "second",
            "third",
            "fourth",
            "fifth",
            "sixth",
            "seventh",
            "eighth",
            "ninth",
            "tenth",
        ],
        start=1,
    )
}


QUANTITY_PATTERN = re.compile(
    r"(?:make (?:it|that)|"
    r"(?:set|change) (?:it|that) to) "
    r"([a-z]+|[0-9]{1,3})"
)


ADJUSTMENT_PATTERN = re.compile(
    r"(increase|decrease) (?:it|that) by "
    r"([a-z]+|[0-9]{1,3})"
)


CHOICE_PATTERN = re.compile(
    r"(?:the |option |number |"
    r"i choose |i pick |i'll take the )?"
    r"([a-z]+|[0-9]{1,3}(?:st|nd|rd|th)?)"
    r"(?: one| option)?"
)


def normalize_message(message: str) -> str:
    # Preserve internal punctuation, negation and conditions.
    value = message.casefold().strip()
    value = value.replace("\u2019", "'")
    value = re.sub(r"\s+", " ", value)

    return value.rstrip(".!?").strip()


def single_action(
    kind: str,
    *,
    reason: str = "explicit_action",
    **fields,
) -> IntentResolution:
    plan = IntentPlan.model_validate(
        {
            "steps": [
                {
                    "id": "action",
                    "action": {
                        "kind": kind,
                        **fields,
                    },
                },
            ],
        }
    )

    return IntentResolution(
        route="PLAN",
        reason=reason,
        plan=plan,
    )


def clarification(
    question: str,
    reason: str,
) -> IntentResolution:
    return single_action(
        "conversation.clarify",
        reason=reason,
        question=question,
    )


def parse_number(value: str) -> int | None:
    if value.isascii() and value.isdecimal():
        return int(value)

    return NUMBER_WORDS.get(value)


def parse_ordinal(message: str) -> int | None:
    match = CHOICE_PATTERN.fullmatch(message)

    if match is None:
        return None

    value = match.group(1)

    if value in ORDINAL_WORDS:
        return ORDINAL_WORDS[value]

    numeric = re.fullmatch(
        r"([0-9]{1,3})(?:st|nd|rd|th)?",
        value,
    )

    if numeric is None:
        return None

    return int(numeric.group(1))


def resolve_pending_choice(
    message: str,
    context: ConversationContext,
    *,
    cart: CartView | None,
    now: datetime,
) -> IntentResolution | None:
    execution = context.intent_execution

    if execution is None:
        return None

    pending = execution.pending

    if execution.status != "WAITING_FOR_INPUT" or pending is None or pending.kind != "choice":
        return None

    ordinal = parse_ordinal(message)

    if ordinal is None:
        return None

    if now >= pending.expires_at:
        return IntentResolution("BLOCKED", "choice_expired")

    if cart is not None and cart.version != pending.cart_version:
        return IntentResolution("BLOCKED", "choice_cart_changed")

    if not 1 <= ordinal <= len(pending.options):
        return IntentResolution("BLOCKED", "choice_out_of_range")

    # This identifies a proposed selection, not authorization
    # to mutate the cart or place an order.
    return IntentResolution(
        route="PENDING_CHOICE",
        reason="explicit_option_selection",
        choice=ChoiceReply(
            interaction_id=pending.id,
            ordinal=ordinal,
        ),
    )


def resolve_quantity(
    message: str,
    cart: CartView | None,
) -> IntentResolution | None:
    quantity_match = QUANTITY_PATTERN.fullmatch(message)
    adjustment_match = ADJUSTMENT_PATTERN.fullmatch(message)

    if quantity_match is None and adjustment_match is None:
        return None

    if quantity_match is not None:
        number = parse_number(quantity_match.group(1))
        operation = "cart.set_quantity"
        fields = {"quantity": number}
    else:
        direction, amount = adjustment_match.groups()
        number = parse_number(amount)
        operation = "cart.adjust_quantity"

        delta = -number if number is not None and direction == "decrease" else number

        fields = {"delta": delta}

    if number is None:
        return None

    if not 1 <= number <= 100:
        return clarification(
            "Please specify a quantity between 1 and 100.",
            "invalid_quantity",
        )

    if cart is not None:
        if not cart.items:
            return clarification(
                "Which dish would you like to order?",
                "empty_cart_reference",
            )

        if len(cart.items) > 1:
            return clarification(
                "Which item in your cart should I change?",
                "ambiguous_cart_reference",
            )

    # Leave the contextual reference unresolved.
    # The executor must verify the current entity and cart version.
    return single_action(
        operation,
        reason="contextual_quantity_edit",
        target={"source": "context"},
        **fields,
    )


SELECTED_ADD_PATTERN = re.compile(
    r"(?:please )?add "
    r"(?:(?P<amount>[a-z]+|[0-9]{1,3}) of )?"
    r"(?P<target>it|this(?: dish)?|that(?: dish)?|"
    r"those|these|(?:the )?selected dish)"
    r"(?: to (?:my|the) cart)?"
)


def resolve_selected_add(
    message,
    context,
    *,
    cart,
    now,
):
    match = SELECTED_ADD_PATTERN.fullmatch(message)

    if match is None:
        return None

    amount = match.group("amount")
    quantity = parse_number(amount) if amount is not None else 1

    if (
        quantity is None
        or not 1 <= quantity <= 100
        or (amount is None and match.group("target") in {"these", "those"})
    ):
        return clarification(
            "How many portions would you like to add?",
            "invalid_selected_quantity",
        )

    previous = context.intent_execution

    if previous is None or previous.status != "REPLAN_REQUIRED" or previous.selected_option is None:
        return clarification(
            "Which dish would you like me to add?",
            "missing_selected_dish",
        )

    if cart is None:
        return IntentResolution("BLOCKED", "selection_cart_missing")

    try:
        execution = selected_add_execution(
            previous,
            quantity=quantity,
            cart_version=cart.version,
            now=now,
        )
    except PlanTransitionError:
        return IntentResolution("BLOCKED", "selection_stale")

    return IntentResolution(
        route="SELECTED_ADD",
        reason="explicit_selected_dish_addition",
        execution=execution,
    )


RELATIVE_SWAP_PATTERN = re.compile(
    r"(?:please )?(?:swap|replace|change) "
    r"(?:the |my )?(?P<target>[^,;!?]+?) "
    r"(?:for|with|to) (?:something|a dish|another dish) "
    r"(?:less spicy|milder)"
)

QUANTITY_PREVIEW_PATTERN = re.compile(
    r"(?P<quantity>(?:make|set|change|increase|decrease) .+?)"
    r",? (?:and then|then|and) "
    r"(?:checkout|preview checkout|preview the order|"
    r"preview my order|review my order)"
)


def resolve_relative_swap(message, cart):
    match = RELATIVE_SWAP_PATTERN.fullmatch(message)

    if match is None:
        return None

    if cart is None or not cart.items:
        return clarification(
            "Which item in your cart would you like to replace?",
            "missing_swap_target",
        )

    target = match.group("target")

    if target in {"it", "this", "that", "this dish", "that dish"}:
        matches = list(cart.items)

    else:
        matches = [item for item in cart.items if normalize_message(item.name) == target]

        if not matches:
            # A partial name can identify a cart item only if
            # the complete token sequence uniquely matches it.
            requested = re.findall(r"\w+", target)

            if not requested:
                return clarification(
                    "Which exact dish should I replace?",
                    "missing_swap_target",
                )

            for item in cart.items:
                tokens = re.findall(r"\w+", item.name.casefold())
                size = len(requested)

                if any(
                    tokens[index : index + size] == requested
                    for index in range(len(tokens) - size + 1)
                ):
                    matches.append(item)

    if len(matches) != 1:
        return clarification(
            "Which exact dish in your cart should I replace?",
            "ambiguous_swap_target",
        )

    return IntentResolution(
        route="RELATIVE_SWAP",
        reason="explicit_milder_replacement",
        target_dish_id=matches[0].dish_id,
    )


def resolve_quantity_preview(message, cart):
    match = QUANTITY_PREVIEW_PATTERN.fullmatch(message)

    if match is None:
        return None

    quantity = resolve_quantity(match.group("quantity"), cart)

    if quantity is None:
        return None

    if quantity.plan.steps[0].action.kind == "conversation.clarify":
        return quantity

    payload = quantity.plan.model_dump()

    payload["steps"].append(
        {
            "id": "preview",
            "depends_on": [payload["steps"][0]["id"]],
            "action": {"kind": "checkout.preview"},
        }
    )

    return IntentResolution(
        route="PLAN",
        reason="explicit_quantity_then_preview",
        plan=IntentPlan.model_validate(payload),
    )


def resolve_turn(
    request: TurnRequest,
    context: ConversationContext,
    *,
    now: datetime,
    cart: CartView | None = None,
) -> IntentResolution:
    execution = context.intent_execution

    if execution is not None and execution.status in {
        "RUNNING",
        "RECONCILIATION_REQUIRED",
    }:
        return IntentResolution(
            "BLOCKED",
            "prior_execution_unresolved",
        )

    # Existing explicit UI actions retain their trusted path.
    if request.action != "MESSAGE":
        return IntentResolution(
            "TRUSTED_CHECKOUT",
            "explicit_checkout_action",
        )

    message = normalize_message(request.message or "")

    choice = resolve_pending_choice(
        message,
        context,
        cart=cart,
        now=now,
    )

    if choice is not None:
        return choice

    selected_add = resolve_selected_add(
        message,
        context,
        cart=cart,
        now=now,
    )

    if selected_add is not None:
        return selected_add

    swap = resolve_relative_swap(message, cart)

    if swap is not None:
        return swap

    composite = resolve_quantity_preview(message, cart)

    if composite is not None:
        return composite

    if message in CONSENT_MESSAGES:
        # The existing consent controller must validate whether
        # a matching, current checkout actually exists.
        return IntentResolution(
            "TRUSTED_CHECKOUT",
            "possible_explicit_consent",
        )

    if message in SIMPLE_ACTIONS:
        return single_action(SIMPLE_ACTIONS[message])

    order_match = ORDER_ID_PATTERN.fullmatch(message)

    if order_match is not None:
        operation, order_id = order_match.groups()

        return single_action(
            f"orders.{operation}",
            reason="explicit_order_id",
            target={
                "source": "id",
                "value": order_id,
            },
        )

    if message in ORDER_ACTIONS:
        return single_action(
            ORDER_ACTIONS[message],
            target={"source": "context"},
        )

    if execution is not None and execution.status == "WAITING_FOR_INPUT":
        # A new or compound message can change the pending request.
        # Do not guess that it answers the old question.
        return IntentResolution(
            "SEMANTIC",
            "pending_interaction_requires_interpretation",
        )

    quantity = resolve_quantity(message, cart)

    if quantity is not None:
        return quantity

    return IntentResolution(
        "SEMANTIC",
        "natural_language_interpretation_required",
    )
