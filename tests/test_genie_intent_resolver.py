from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.cart.schemas import CartLine, CartView
from backend.genie.intent_resolver import resolve_turn
from backend.genie.intents import IntentPlan
from backend.genie.plan_state import (
    EntityOption,
    IntentExecution,
    PendingInteraction,
    fail_step,
    offer_interaction,
    start_step,
)
from backend.genie.schemas import ConversationContext, TurnRequest

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def resolve(message, context=None, cart=None):
    return resolve_turn(
        TurnRequest(
            client_request_id=uuid4(),
            message=message,
        ),
        context or ConversationContext(),
        cart=cart,
        now=NOW,
    )


def cart_snapshot(*dish_ids, version=0):
    items = [
        CartLine(
            dish_id=dish_id,
            name=f"Dish {dish_id}",
            restaurant_id="restaurant-a",
            quantity=1,
            veg_type="veg",
            jain_friendly=False,
            allergens=[],
            unit_price_paise=10000,
            line_total_paise=10000,
        )
        for dish_id in dish_ids
    ]

    return CartView(
        cart_id=uuid4(),
        version=version,
        restaurant=None,
        items=items,
        total_paise=10000 * len(items),
        total_rupees=100 * len(items),
        eta_minutes=None,
        budget_paise=50000,
        checkout_eligible=bool(items),
        requires_additional_approval=False,
        issues=[],
    )


def pending_context(expires_at=None):
    state = IntentExecution(
        plan=IntentPlan.model_validate(
            {
                "steps": [
                    {
                        "id": "select",
                        "action": {
                            "kind": "cart.add",
                            "target": {"source": "context"},
                        },
                    },
                ],
            }
        ),
    )

    state = offer_interaction(
        state,
        PendingInteraction(
            kind="choice",
            question="Which dish would you like?",
            cart_version=3,
            expires_at=expires_at or NOW + timedelta(minutes=5),
            options=[
                EntityOption(
                    entity="dish",
                    resource_id="dish-a",
                    label="Plain dosa",
                ),
                EntityOption(
                    entity="dish",
                    resource_id="dish-b",
                    label="Masala dosa",
                ),
            ],
        ),
    )

    return ConversationContext(intent_execution=state)


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("Show my cart!", "cart.view"),
        ("  VIEW   CART ", "cart.view"),
        ("clear my cart", "cart.clear"),
        ("Checkout", "checkout.preview"),
        ("review my order", "checkout.preview"),
        ("show order history", "orders.history"),
        ("track my last order", "orders.track"),
        ("cancel my order", "orders.cancel"),
        ("reorder my last order", "orders.reorder"),
        ("show my preferences", "preferences.view"),
        ("what can you do?", "conversation.help"),
    ],
)
def test_explicit_actions(message, kind):
    result = resolve(message)

    assert result.route == "PLAN"
    assert result.plan.steps[0].action.kind == kind


@pytest.mark.parametrize(
    "message",
    [
        "don't clear my cart",
        "do not checkout",
        "clear my cart only if it is over budget",
        "show my cart and then checkout",
        "make it two, without dairy",
        "yes, but change the quantity first",
        "do not cancel my order",
        "find a spicy lunch under 250",
        "add a second dish if delivery is fast enough",
    ],
)
def test_complex_or_negated_messages_require_semantics(message):
    result = resolve(message)

    assert result.route == "SEMANTIC"
    assert result.plan is None


@pytest.mark.parametrize(
    "message",
    [
        "yes",
        "confirm order",
        "place my order",
        "cancel checkout",
    ],
)
def test_consent_remains_with_trusted_controller(message):
    result = resolve(message)

    assert result.route == "TRUSTED_CHECKOUT"
    assert result.plan is None


def test_explicit_ui_confirmation_preserved():
    result = resolve_turn(
        TurnRequest(
            client_request_id=uuid4(),
            action="CONFIRM_CHECKOUT",
            target_checkout_id=uuid4(),
        ),
        ConversationContext(),
        now=NOW,
    )

    assert result.route == "TRUSTED_CHECKOUT"
    assert result.plan is None


def test_contextual_quantity_edit():
    result = resolve(
        "make it two",
        cart=cart_snapshot("dish-a"),
    )

    assert result.route == "PLAN"

    action = result.plan.steps[0].action

    assert action.kind == "cart.set_quantity"
    assert action.quantity == 2
    assert action.target.source == "context"


def test_quantity_without_cart_snapshot_is_unresolved():
    result = resolve("make it three")

    assert result.route == "PLAN"
    assert result.plan.steps[0].action.target.source == "context"


def test_empty_cart_needs_clarification():
    result = resolve(
        "make it two",
        cart=cart_snapshot(),
    )

    assert result.plan.steps[0].action.kind == "conversation.clarify"
    assert result.reason == "empty_cart_reference"


def test_multiple_cart_items_need_clarification():
    result = resolve(
        "make it two",
        cart=cart_snapshot("dish-a", "dish-b"),
    )

    assert result.plan.steps[0].action.kind == "conversation.clarify"
    assert result.reason == "ambiguous_cart_reference"


def test_explicit_quantity_adjustment():
    result = resolve("decrease it by two")

    action = result.plan.steps[0].action

    assert action.kind == "cart.adjust_quantity"
    assert action.delta == -2


@pytest.mark.parametrize(
    "message",
    [
        "make it zero",
        "make it 101",
        "increase it by zero",
    ],
)
def test_invalid_quantity_never_mutates_cart(message):
    result = resolve(message)

    assert result.plan.steps[0].action.kind == "conversation.clarify"


@pytest.mark.parametrize(
    "message",
    [
        "second",
        "the second one",
        "option 2",
        "2nd",
        "I'll take the second one",
    ],
)
def test_pending_choice_resolution(message):
    context = pending_context()

    result = resolve(
        message,
        context,
        cart_snapshot(version=3),
    )

    assert result.route == "PENDING_CHOICE"
    assert result.choice.ordinal == 2
    assert result.choice.interaction_id == (context.intent_execution.pending.id)


def test_ordinal_without_pending_options_is_not_guessed():
    assert resolve("the second one").route == "SEMANTIC"


def test_conditional_selection_requires_semantics():
    result = resolve(
        "the second one if it contains no peanuts",
        pending_context(),
    )

    assert result.route == "SEMANTIC"


def test_expired_choice_blocked():
    context = pending_context(expires_at=NOW - timedelta(seconds=1))

    result = resolve("option 2", context)

    assert result.route == "BLOCKED"
    assert result.reason == "choice_expired"


def test_cart_change_blocks_selection():
    result = resolve(
        "option 2",
        pending_context(),
        cart_snapshot(version=4),
    )

    assert result.route == "BLOCKED"
    assert result.reason == "choice_cart_changed"


def test_out_of_range_choice_blocked():
    result = resolve("option 3", pending_context())

    assert result.route == "BLOCKED"
    assert result.reason == "choice_out_of_range"


def test_pending_question_not_confused_with_quantity_edit():
    result = resolve("make it two", pending_context())

    assert result.route == "SEMANTIC"


def test_unknown_mutation_blocks_new_workflow():
    state = start_step(
        IntentExecution(
            plan=IntentPlan.model_validate(
                {
                    "steps": [
                        {
                            "id": "clear",
                            "action": {"kind": "cart.clear"},
                        },
                    ],
                }
            ),
        ),
        "clear",
    )

    state = fail_step(
        state,
        code="UNKNOWN_OUTCOME",
        uncertain=True,
    )

    result = resolve(
        "checkout",
        ConversationContext(intent_execution=state),
    )

    assert result.route == "BLOCKED"
    assert result.reason == "prior_execution_unresolved"
