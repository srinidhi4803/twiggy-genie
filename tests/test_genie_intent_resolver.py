from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from backend.cart.schemas import CartLine, CartView
from backend.genie.intent_resolver import resolve_turn
from backend.genie.intents import IntentPlan
from backend.genie.plan_state import (
    ChoiceReply,
    EntityOption,
    IntentExecution,
    PendingInteraction,
    StepReceipt,
    complete_step,
    fail_step,
    offer_interaction,
    resolve_choice,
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
        "okay",
        "OK!",
        "sure",
        "alright",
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


def selected_context():
    plan = IntentPlan.model_validate(
        {
            "constraints": {
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 400,
                "max_eta_minutes": 30,
            },
            "steps": [
                {
                    "id": "find",
                    "action": {
                        "kind": "discovery.guided",
                        "constraints": {
                            "max_price": 200,
                        },
                    },
                },
            ],
        }
    )

    dish = EntityOption(
        entity="dish",
        resource_id="dish-a",
        label="Eligible dish",
        restaurant_id="restaurant-a",
    )

    state = start_step(IntentExecution(plan=plan), "find")

    state = complete_step(
        state,
        StepReceipt(
            step_id="find",
            entities=[dish],
            requires_selection=True,
        ),
    )

    state = offer_interaction(
        state,
        PendingInteraction(
            kind="choice",
            resume_plan=False,
            question="Which dish?",
            options=[dish],
            cart_version=3,
            expires_at=NOW + timedelta(minutes=5),
        ),
    )

    state = resolve_choice(
        state,
        ChoiceReply(
            interaction_id=state.pending.id,
            ordinal=1,
        ),
        cart_version=3,
        now=NOW,
    )

    return ConversationContext(intent_execution=state)


@pytest.mark.parametrize(
    ("message", "quantity"),
    [
        ("add it", 1),
        ("Add that dish to my cart", 1),
        ("please add the selected dish", 1),
        ("add two of those to my cart", 2),
        ("add 3 of it", 3),
    ],
)
def test_selected_add_without_model(message, quantity):
    result = resolve(
        message,
        selected_context(),
        cart_snapshot(version=3),
    )

    assert result.route == "SELECTED_ADD"

    execution = result.execution

    assert execution.cursor == 1
    assert execution.status == "READY"
    assert execution.selected_option.resource_id == "dish-a"
    assert execution.current_step.action.kind == "cart.add"
    assert execution.current_step.action.quantity == quantity
    assert execution.plan.constraints.budget == 400
    assert execution.plan.constraints.allergens == ["peanut"]
    assert execution.plan.steps[0].action.constraints.max_price == 200


def test_selected_add_rejects_cart_change():
    result = resolve(
        "add it",
        selected_context(),
        cart_snapshot(version=4),
    )

    assert result.route == "BLOCKED"


def test_selected_add_rejects_expired_selection():
    context = selected_context()

    result = resolve_turn(
        TurnRequest(
            client_request_id=uuid4(),
            message="add it",
        ),
        context,
        cart=cart_snapshot(version=3),
        now=NOW + timedelta(minutes=6),
    )

    assert result.route == "BLOCKED"


def test_selected_add_requires_actual_selection():
    result = resolve("add it", cart=cart_snapshot())

    assert result.route == "PLAN"
    assert result.plan.steps[0].action.kind == "conversation.clarify"


@pytest.mark.parametrize(
    "message",
    [
        "do not add it",
        "add it if it arrives faster",
        "add it, but without dairy",
    ],
)
def test_complex_selected_commands_are_not_autoexecuted(message):
    result = resolve(
        message,
        selected_context(),
        cart_snapshot(version=3),
    )

    assert result.route == "SEMANTIC"


@pytest.mark.parametrize(
    ("command", "kind"),
    [
        ("track", "orders.track"),
        ("cancel", "orders.cancel"),
    ],
)
def test_explicit_order_id_resolution(command, kind):
    order_id = uuid4()

    result = resolve(f"{command} order {order_id}")

    assert result.route == "PLAN"

    action = result.plan.steps[0].action

    assert action.kind == kind
    assert action.target.source == "id"
    assert action.target.value == str(order_id)


def test_conditional_order_cancellation_not_deterministic():
    order_id = uuid4()

    assert resolve(f"cancel order {order_id} only if it is late").route == "SEMANTIC"


def test_relative_swap_resolves_unique_cart_name():
    cart = cart_snapshot("dish-a")

    cart.items[0].name = "Test Paneer Bowl"

    result = resolve(
        "swap the paneer for something less spicy",
        cart=cart,
    )

    assert result.route == "RELATIVE_SWAP"
    assert result.target_dish_id == "dish-a"


def test_relative_swap_is_not_specific_to_paneer():
    cart = cart_snapshot("dish-a")

    cart.items[0].name = "Mixed Vegetable Rice"

    result = resolve(
        "replace the vegetable rice with something milder",
        cart=cart,
    )

    assert result.route == "RELATIVE_SWAP"
    assert result.target_dish_id == "dish-a"


def test_relative_swap_ambiguous_name_requires_clarification():
    cart = cart_snapshot("dish-a", "dish-b")

    cart.items[0].name = "Paneer Rice"
    cart.items[1].name = "Paneer Bowl"

    result = resolve(
        "swap the paneer for something less spicy",
        cart=cart,
    )

    assert result.route == "PLAN"
    assert result.plan.steps[0].action.kind == "conversation.clarify"


@pytest.mark.parametrize(
    "message",
    [
        "do not swap the paneer for something less spicy",
        "swap the paneer for something less spicy if it is cheaper",
    ],
)
def test_conditional_swap_requires_semantics(message):
    assert (
        resolve(
            message,
            cart=cart_snapshot("dish-a"),
        ).route
        == "SEMANTIC"
    )


def test_quantity_then_preview_is_composite():
    result = resolve(
        "make it two, then preview checkout",
        cart=cart_snapshot("dish-a"),
    )

    assert result.route == "PLAN"
    assert result.plan.is_composite

    assert [step.action.kind for step in result.plan.steps] == [
        "cart.set_quantity",
        "checkout.preview",
    ]

    assert result.plan.steps[0].action.quantity == 2


def test_ambiguous_quantity_does_not_preview():
    result = resolve(
        "make it two then preview checkout",
        cart=cart_snapshot("dish-a", "dish-b"),
    )

    assert len(result.plan.steps) == 1
    assert result.plan.steps[0].action.kind == "conversation.clarify"


def test_rc8a_personalized_recommendation_is_read_only_without_model():
    context = ConversationContext(constraints={"diet": "veg", "allergens": ["egg"], "budget": 350})
    result = resolve("Recommend food based on my order history.", context)
    assert result.route == "PLAN"
    assert len(result.plan.steps) == 1
    action = result.plan.steps[0].action
    assert action.kind == "discovery.recommend"
    assert action.constraints.ranking == "personalized"
    assert action.constraints.budget == 350
    assert action.constraints.allergens == ["egg"]
    assert resolve("Something nice please.").route == "SEMANTIC"
    assert resolve("Don't use my order history.").route == "SEMANTIC"
