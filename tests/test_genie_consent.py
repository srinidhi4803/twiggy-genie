from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from backend.auth.schemas import EvalTokenRequest
from backend.auth.security import authenticate_token
from backend.auth.service import create_evaluation_user
from backend.cart.schemas import AddToCartRequest, UpdateCartRequest
from backend.cart.service import add_to_cart, update_cart
from backend.catalogue.ingestion import CatalogueSource, seed_catalogue
from backend.db import get_session_factory
from backend.genie.consent import (
    apply_user_consent,
    record_preview,
    require_authorized_checkout,
)
from backend.genie.schemas import TurnRequest
from backend.genie.state import (
    GenieError,
    begin_turn,
    create_conversation,
    finish_turn,
)
from backend.models import Dish, GenieCheckout, Order, Restaurant, User
from backend.orders.checkout import preview_order


@pytest.fixture
def checkout_data():
    suffix = uuid4().hex[:8]

    city = f"Genie Consent Test {suffix}"
    restaurant_id = f"R{suffix}"
    dish_id = f"D{suffix}"

    catalogue = CatalogueSource.model_validate(
        {
            "restaurants": [
                {
                    "id": restaurant_id,
                    "name": "Consent Test Kitchen",
                    "city": city,
                    "cuisine": "Indian",
                    "description": "Synthetic fixture",
                    "lat": 17.4,
                    "lng": 78.4,
                    "rating": 4.5,
                    "open_hours": "10:00-23:00",
                    "is_open": True,
                    "price_band": 2,
                }
            ],
            "dishes": [
                {
                    "id": dish_id,
                    "restaurant_id": restaurant_id,
                    "name": "Test Paneer Bowl",
                    "veg_type": "veg",
                    "jain_friendly": True,
                    "spice_level": 2,
                    "allergens": [],
                    "price": 125,
                    "prep_minutes": 15,
                    "rating": 4.5,
                }
            ],
        }
    )

    with get_session_factory().begin() as session:
        seed_catalogue(session, catalogue)

        user_ids = []

        for _ in range(2):
            grant = create_evaluation_user(
                session,
                EvalTokenRequest(
                    diet="veg",
                    allergens=[],
                    city=city,
                    budget=3000,
                ),
            )

            user_ids.append(authenticate_token(session, grant.token, "mcp").user_id)

    try:
        yield (
            user_ids[0],
            user_ids[1],
            dish_id,
            Fernet(Fernet.generate_key()),
        )
    finally:
        with get_session_factory().begin() as session:
            session.execute(delete(Order).where(Order.user_id.in_(user_ids)))

            session.execute(delete(User).where(User.id.in_(user_ids)))

            session.execute(delete(Dish).where(Dish.id == dish_id))

            session.execute(delete(Restaurant).where(Restaurant.id == restaurant_id))


def start_turn(user_id, conversation_id, message):
    with get_session_factory().begin() as session:
        return begin_turn(
            session,
            user_id,
            conversation_id,
            TurnRequest(
                client_request_id=uuid4(),
                message=message,
            ),
        ).lease


def finish(lease, message):
    with get_session_factory().begin() as session:
        finish_turn(
            session,
            lease,
            assistant_message=message,
        )


def prepare(checkout_data, quantity=1, *, complete=True):
    user_id, _, dish_id, cipher = checkout_data

    with get_session_factory().begin() as session:
        conversation = create_conversation(session, user_id).id

    lease = start_turn(
        user_id,
        conversation,
        "Order paneer bowl",
    )

    with get_session_factory().begin() as session:
        add_to_cart(
            session,
            user_id,
            AddToCartRequest(
                dish_id=dish_id,
                quantity=quantity,
            ),
        )

        preview = preview_order(session, user_id)

    with get_session_factory().begin() as session:
        pending = record_preview(
            session,
            lease,
            preview,
            cipher=cipher,
        )

    if complete:
        finish(lease, "Please review and confirm the cart.")

    return conversation, lease, pending, preview


def confirm(user_id, conversation_id, message="yes"):
    lease = start_turn(
        user_id,
        conversation_id,
        message,
    )

    with get_session_factory().begin() as session:
        result = apply_user_consent(session, lease)

    return lease, result


def test_checkout_requires_distinct_user_turn(checkout_data):
    _, _, cipher_dish, cipher = checkout_data

    assert cipher_dish

    _, lease, pending, _ = prepare(
        checkout_data,
        complete=False,
    )

    with pytest.raises(GenieError) as error, get_session_factory().begin() as session:
        require_authorized_checkout(
            session,
            lease,
            pending.checkout_id,
            cipher=cipher,
        )

    assert error.value.code == "CHECKOUT_NOT_AUTHORIZED"


@pytest.mark.parametrize("reply", ["yes", "okay", "OK!", "sure", "alright", "go ahead"])
def test_explicit_consent_and_encrypted_confirmation(checkout_data, reply):
    user_id, _, _, cipher = checkout_data

    conversation, _, pending, preview = prepare(checkout_data)

    with get_session_factory()() as session:
        record = session.get(
            GenieCheckout,
            pending.checkout_id,
        )

        assert record.confirmation_ciphertext != preview.confirmation_id
        assert "confirmation_id" not in record.preview

    lease, approved = confirm(user_id, conversation, reply)

    assert approved.status == "AUTHORIZED"

    with get_session_factory().begin() as session:
        grant = require_authorized_checkout(
            session,
            lease,
            pending.checkout_id,
            cipher=cipher,
        )

        assert grant.confirmation_id == preview.confirmation_id


@pytest.mark.parametrize(("first_reply", "second_reply"), [("yes", "yes"), ("okay", "sure")])
def test_high_value_requires_two_distinct_turns(checkout_data, first_reply, second_reply):
    user_id, _, _, cipher = checkout_data

    conversation, _, pending, _ = prepare(
        checkout_data,
        quantity=20,
    )

    first, decision = confirm(user_id, conversation, first_reply)

    assert decision.status == "AWAITING_HIGH_VALUE_CONFIRMATION"

    with get_session_factory().begin() as session:
        repeated = apply_user_consent(session, first)

        assert repeated.status == "AWAITING_HIGH_VALUE_CONFIRMATION"

    with pytest.raises(GenieError), get_session_factory().begin() as session:
        require_authorized_checkout(
            session,
            first,
            pending.checkout_id,
            cipher=cipher,
        )

    finish(first, "This exceeds INR 2000. Confirm again.")

    second, approved = confirm(user_id, conversation, second_reply)

    assert approved.status == "AUTHORIZED"

    with get_session_factory().begin() as session:
        grant = require_authorized_checkout(
            session,
            second,
            pending.checkout_id,
            cipher=cipher,
        )

        assert grant.requires_high_value_approval

        stored = session.get(
            GenieCheckout,
            pending.checkout_id,
        )

        assert stored.first_approval_turn_id == first.turn_id
        assert stored.second_approval_turn_id == second.turn_id
        assert first.turn_id != second.turn_id


@pytest.mark.parametrize(
    "reply", ["yes, but make it two", "okay, but make it two", "okay?", "not okay"]
)
def test_conditional_yes_invalidates_old_preview(checkout_data, reply):
    user_id, _, _, _ = checkout_data

    conversation, _, pending, _ = prepare(checkout_data)

    _, result = confirm(
        user_id,
        conversation,
        reply,
    )

    assert result.status == "INVALIDATED"

    with get_session_factory()() as session:
        record = session.get(
            GenieCheckout,
            pending.checkout_id,
        )

        assert record.confirmation_ciphertext is None


def test_confirmation_cannot_cross_users(checkout_data):
    _, foreign_user, _, _ = checkout_data

    _, _, pending, _ = prepare(checkout_data)

    with get_session_factory().begin() as session:
        conversation = create_conversation(
            session,
            foreign_user,
        ).id

        lease = begin_turn(
            session,
            foreign_user,
            conversation,
            TurnRequest(
                client_request_id=uuid4(),
                action="CONFIRM_CHECKOUT",
                target_checkout_id=pending.checkout_id,
            ),
        ).lease

    with pytest.raises(GenieError) as error, get_session_factory().begin() as session:
        apply_user_consent(session, lease)

    assert error.value.code == "CHECKOUT_NOT_FOUND"


def test_expired_genie_preview(checkout_data):
    user_id, _, _, _ = checkout_data

    conversation, _, pending, _ = prepare(checkout_data)

    with get_session_factory().begin() as session:
        record = session.get(
            GenieCheckout,
            pending.checkout_id,
        )

        now = datetime.now(UTC)

        record.created_at = now - timedelta(minutes=10)
        record.expires_at = now - timedelta(minutes=5)

    _, result = confirm(user_id, conversation)

    assert result.status == "EXPIRED"


def test_cart_change_invalidates_genie_preview(checkout_data):
    user_id, _, dish_id, _ = checkout_data

    conversation, _, _, _ = prepare(checkout_data)

    with get_session_factory().begin() as session:
        update_cart(
            session,
            user_id,
            UpdateCartRequest(
                operation="set_quantity",
                dish_id=dish_id,
                quantity=2,
            ),
        )

    _, result = confirm(user_id, conversation)

    assert result.status == "INVALIDATED"


def test_database_rejects_authorization_without_consent(checkout_data):
    _, _, pending, _ = prepare(checkout_data)

    with pytest.raises(IntegrityError), get_session_factory().begin() as session:
        record = session.get(
            GenieCheckout,
            pending.checkout_id,
        )

        record.status = "AUTHORIZED"

        session.flush()


class CheckoutTestClient:
    def __init__(self, user_id, *, lose_response=False, commit=True):
        self.user_id = user_id
        self.lose_response = lose_response
        self.commit = commit
        self.calls = 0

    async def call_tool(self, name, arguments):
        from types import SimpleNamespace

        from backend.orders.checkout import place_order

        assert name == "place_order"
        self.calls += 1

        if self.commit:
            with get_session_factory().begin() as session:
                result = place_order(
                    session,
                    self.user_id,
                    arguments["confirmation_id"],
                )

        if self.lose_response or not self.commit:
            raise TimeoutError("Simulated transport interruption")

        return SimpleNamespace(
            is_error=False,
            structured_content=result.model_dump(mode="json"),
        )


def test_dispatch_without_consent_is_blocked(checkout_data):
    import asyncio

    from backend.genie.dispatch import execute_authorized_checkout

    user_id, _, _, cipher = checkout_data
    _, lease, pending, _ = prepare(checkout_data, complete=False)
    client = CheckoutTestClient(user_id)

    with pytest.raises(GenieError):
        asyncio.run(
            execute_authorized_checkout(
                lease,
                client,
                pending.checkout_id,
                cipher=cipher,
            )
        )

    assert client.calls == 0


def test_trusted_dispatch_places_confirmed_order(checkout_data):
    import asyncio

    from backend.genie.dispatch import execute_authorized_checkout

    user_id, _, _, cipher = checkout_data
    _, preview_lease, pending, _ = prepare(checkout_data)

    lease, authorization = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    assert authorization.status == "AUTHORIZED"

    client = CheckoutTestClient(user_id)

    result = asyncio.run(
        execute_authorized_checkout(
            lease,
            client,
            pending.checkout_id,
            cipher=cipher,
        )
    )

    assert result.ok
    assert result.data["order_id"]
    assert client.calls == 1

    finish(lease, "Your order has been placed.")


def test_dispatch_recovers_lost_order_response(checkout_data):
    import asyncio

    from backend.genie.dispatch import execute_authorized_checkout

    user_id, _, _, cipher = checkout_data
    _, preview_lease, pending, _ = prepare(checkout_data)

    lease, authorization = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    assert authorization.status == "AUTHORIZED"

    client = CheckoutTestClient(user_id, lose_response=True)

    result = asyncio.run(
        execute_authorized_checkout(
            lease,
            client,
            pending.checkout_id,
            cipher=cipher,
        )
    )

    assert result.ok
    assert result.data["order_id"]
    assert client.calls == 1

    finish(lease, "Your order has been verified.")


def test_dispatch_unknown_outcome_does_not_retry(checkout_data):
    import asyncio

    from backend.genie.dispatch import execute_authorized_checkout

    user_id, _, _, cipher = checkout_data
    _, preview_lease, pending, _ = prepare(checkout_data)

    lease, authorization = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    assert authorization.status == "AUTHORIZED"

    client = CheckoutTestClient(
        user_id,
        lose_response=True,
        commit=False,
    )

    result = asyncio.run(
        execute_authorized_checkout(
            lease,
            client,
            pending.checkout_id,
            cipher=cipher,
        )
    )

    assert not result.ok
    assert result.outcome_unknown
    assert client.calls == 1

    with pytest.raises(GenieError):
        finish(lease, "Your order has been placed.")


def test_trusted_dispatch_high_value_second_approval(checkout_data):
    import asyncio

    from backend.genie.dispatch import execute_authorized_checkout

    user_id, _, _, cipher = checkout_data
    _, preview_lease, pending, _ = prepare(
        checkout_data,
        quantity=20,
    )

    first_lease, _first = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    client = CheckoutTestClient(user_id)

    with pytest.raises(GenieError):
        asyncio.run(
            execute_authorized_checkout(
                first_lease,
                client,
                pending.checkout_id,
                cipher=cipher,
            )
        )

    assert client.calls == 0

    finish(first_lease, "Please confirm the high-value order again.")

    second_lease, second = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    assert second.status == "AUTHORIZED"

    result = asyncio.run(
        execute_authorized_checkout(
            second_lease,
            client,
            pending.checkout_id,
            cipher=cipher,
        )
    )

    assert result.ok
    assert result.data["total_paise"] > 200000
    assert client.calls == 1

    finish(second_lease, "Your order has been placed.")


def expire_execution(lease):
    from datetime import timedelta

    from backend.genie.state import database_now
    from backend.models import GenieTurn

    with get_session_factory().begin() as session:
        turn = session.get(GenieTurn, lease.turn_id)
        turn.lease_expires_at = database_now(session) - timedelta(seconds=1)


def recover_execution(lease):
    from backend.genie.recovery import recover_expired_turn

    with get_session_factory().begin() as session:
        return recover_expired_turn(
            session,
            lease.user_id,
            lease.conversation_id,
            lease.turn_id,
        )


def test_recovery_refuses_active_execution(checkout_data):
    _, lease, _, _ = prepare(checkout_data, complete=False)

    with pytest.raises(GenieError):
        recover_execution(lease)


def test_recovery_fences_delayed_checkout(checkout_data):
    from backend.genie.dispatch import begin_dispatch
    from backend.orders.checkout import place_order
    from backend.policies.constraints import PolicyViolation

    user_id, _, _, cipher = checkout_data
    _, preview_lease, pending, _ = prepare(checkout_data)

    lease, authorization = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    assert authorization.status == "AUTHORIZED"

    ticket = begin_dispatch(
        lease,
        pending.checkout_id,
        cipher,
    )

    expire_execution(lease)

    result = recover_execution(lease)

    assert result["status"] == "INTERRUPTED"
    assert result["recovered_orders"] == []

    # Simulate a delayed original network request.
    with pytest.raises(PolicyViolation), get_session_factory().begin() as session:
        place_order(
            session,
            user_id,
            ticket.confirmation_id,
        )

    assert recover_execution(lease)["replayed"] is True


def test_recovery_finds_committed_order_after_crash(checkout_data):
    from backend.genie.dispatch import begin_dispatch
    from backend.orders.checkout import place_order

    user_id, _, _, cipher = checkout_data
    _, preview_lease, pending, _ = prepare(checkout_data)

    lease, authorization = confirm(
        user_id,
        preview_lease.conversation_id,
    )

    assert authorization.status == "AUTHORIZED"

    ticket = begin_dispatch(
        lease,
        pending.checkout_id,
        cipher,
    )

    with get_session_factory().begin() as session:
        order = place_order(
            session,
            user_id,
            ticket.confirmation_id,
        )

    # Simulate process termination before recording the successful result.
    expire_execution(lease)

    result = recover_execution(lease)

    assert result["status"] == "INTERRUPTED"
    assert len(result["recovered_orders"]) == 1
    assert result["recovered_orders"][0]["order_id"] == str(order.order_id)

    assert recover_execution(lease)["replayed"] is True


def test_recovery_fences_delayed_cart_mutation(checkout_data):
    from uuid import uuid4

    from backend.cart.schemas import AddToCartRequest
    from backend.cart.service import add_to_cart, view_cart
    from backend.genie.state import append_locked_event
    from backend.models import GenieTurn
    from backend.policies.constraints import PolicyViolation

    user_id, _, dish_id, _ = checkout_data
    _, preview_lease, _, _ = prepare(checkout_data)

    lease = start_turn(
        user_id,
        preview_lease.conversation_id,
        "Add another dish",
    )

    with get_session_factory().begin() as session:
        cart = view_cart(session, user_id)
        version = cart.version

        turn = session.get(GenieTurn, lease.turn_id)

        append_locked_event(
            session,
            turn,
            "tool_started",
            {
                "call_id": str(uuid4()),
                "name": "add_to_cart",
                "mutating": True,
                "arguments": {
                    "dish_id": dish_id,
                    "quantity": 1,
                    "expected_version": version,
                },
            },
        )

    expire_execution(lease)

    result = recover_execution(lease)

    assert result["status"] == "INTERRUPTED"

    with get_session_factory().begin() as session:
        assert view_cart(session, user_id).version > version

    with pytest.raises(PolicyViolation), get_session_factory().begin() as session:
        add_to_cart(
            session,
            user_id,
            AddToCartRequest(
                dish_id=dish_id,
                quantity=1,
                expected_version=version,
            ),
        )


async def forbidden_model_factory(**kwargs):
    raise AssertionError("The model must not run during checkout authorization")


def test_controller_confirms_order_without_model(checkout_data):
    import asyncio
    from contextlib import asynccontextmanager

    from backend.genie.controller import run_turn

    user_id, _, _, cipher = checkout_data
    _, preview_lease, _, _ = prepare(checkout_data)

    lease = start_turn(
        user_id,
        preview_lease.conversation_id,
        "yes",
    )

    client = CheckoutTestClient(user_id)

    @asynccontextmanager
    async def connector(*args, **kwargs):
        yield client, {}

    result = asyncio.run(
        run_turn(
            lease,
            connector=connector,
            model_factory=forbidden_model_factory,
            cipher=cipher,
        )
    )

    assert result.status == "COMPLETED"
    assert result.kind == "ORDER_PLACED"
    assert result.payload["order_id"]
    assert client.calls == 1


def test_controller_high_value_stops_after_first_approval(checkout_data):
    import asyncio

    from backend.genie.controller import run_turn

    user_id, _, _, _ = checkout_data
    _, preview_lease, _, _ = prepare(
        checkout_data,
        quantity=20,
    )

    lease = start_turn(
        user_id,
        preview_lease.conversation_id,
        "yes",
    )

    result = asyncio.run(
        run_turn(
            lease,
            connector=forbidden_model_factory,
            model_factory=forbidden_model_factory,
        )
    )

    assert result.status == "COMPLETED"
    assert result.kind == "HIGH_VALUE_CONFIRMATION"
    assert "once more" in result.text


def test_controller_decline_preserves_cart(checkout_data):
    import asyncio

    from backend.cart.service import view_cart
    from backend.genie.controller import run_turn

    user_id, _, _, _ = checkout_data
    _, preview_lease, _, _ = prepare(checkout_data)

    lease = start_turn(
        user_id,
        preview_lease.conversation_id,
        "no",
    )

    result = asyncio.run(
        run_turn(
            lease,
            connector=forbidden_model_factory,
            model_factory=forbidden_model_factory,
        )
    )

    assert result.status == "COMPLETED"
    assert result.kind == "CHECKOUT_DECLINED"

    with get_session_factory().begin() as session:
        cart = view_cart(session, user_id)
        assert cart.items


def test_controller_persists_clarification(checkout_data):
    import asyncio
    from contextlib import asynccontextmanager

    from backend.genie.controller import run_turn
    from backend.genie.providers.base import ModelReply, ModelToolCall
    from backend.genie.schemas import UsageMetrics
    from backend.genie.state import create_conversation
    from backend.models import GenieConversation

    user_id, _, _, _ = checkout_data

    with get_session_factory().begin() as session:
        conversation = create_conversation(session, user_id)

    lease = start_turn(
        user_id,
        conversation.id,
        "I want something",
    )

    class ClarifyingModel:
        async def next_reply(self):
            return ModelReply(
                calls=(
                    ModelToolCall(
                        id="question-1",
                        name="ask_clarification",
                        arguments={"question": "Which cuisine would you prefer?"},
                    ),
                )
            )

        def usage(self):
            return UsageMetrics(
                model_provider="scripted",
                model_name="test-model",
                input_tokens=100,
                output_tokens=20,
            )

    @asynccontextmanager
    async def connector(*args, **kwargs):
        yield None, {}

    @asynccontextmanager
    async def model_factory(**kwargs):
        assert "Which cuisine" not in kwargs["user_prompt"]
        yield ClarifyingModel()

    result = asyncio.run(
        run_turn(
            lease,
            connector=connector,
            model_factory=model_factory,
            structured_workflows=False,
        )
    )

    assert result.kind == "CLARIFICATION"
    assert result.status == "COMPLETED"

    with get_session_factory().begin() as session:
        current = session.get(
            GenieConversation,
            conversation.id,
        )

        assert current.context_state["pending_clarification"] == "Which cuisine would you prefer?"


def test_controller_provider_failure_releases_execution(checkout_data):
    import asyncio
    from contextlib import asynccontextmanager

    from backend.genie.controller import run_turn
    from backend.genie.providers.base import ModelError
    from backend.genie.schemas import UsageMetrics
    from backend.genie.state import create_conversation

    user_id, _, _, _ = checkout_data

    with get_session_factory().begin() as session:
        conversation = create_conversation(session, user_id)

    lease = start_turn(
        user_id,
        conversation.id,
        "Find dosa",
    )

    class UnavailableModel:
        async def next_reply(self):
            raise ModelError(
                "MODEL_UNAVAILABLE",
                "Provider unavailable",
            )

        def usage(self):
            return UsageMetrics()

    @asynccontextmanager
    async def connector(*args, **kwargs):
        yield None, {}

    @asynccontextmanager
    async def model_factory(**kwargs):
        yield UnavailableModel()

    result = asyncio.run(
        run_turn(
            lease,
            connector=connector,
            model_factory=model_factory,
        )
    )

    assert result.status == "FAILED"
    assert result.kind == "MODEL_ERROR"

    next_lease = start_turn(
        user_id,
        conversation.id,
        "Try again",
    )

    assert next_lease.turn_id != lease.turn_id


@pytest.mark.parametrize("previous_preview", [False, True])
def test_explicit_preview_does_not_require_model(checkout_data, monkeypatch, previous_preview):
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import UUID

    from sqlalchemy import select

    from backend.genie.controller import run_turn
    from backend.genie.mcp_client import ToolSpec
    from backend.models import GenieTurn

    user_id, _, dish_id, cipher = checkout_data
    old_checkout_id = None

    if previous_preview:
        _, previous_lease, pending, _ = prepare(checkout_data)
        conversation_id = previous_lease.conversation_id
        old_checkout_id = pending.checkout_id
    else:
        with get_session_factory().begin() as session:
            conversation_id = create_conversation(session, user_id).id

            add_to_cart(
                session,
                user_id,
                AddToCartRequest(dish_id=dish_id, quantity=1),
            )

    monkeypatch.setattr(
        "backend.genie.consent.get_confirmation_cipher",
        lambda: cipher,
    )

    with get_session_factory().begin() as session:
        lease = begin_turn(
            session,
            user_id,
            conversation_id,
            TurnRequest(
                client_request_id=uuid4(),
                action="PREVIEW_CHECKOUT",
            ),
        ).lease

    calls = []

    class PreviewClient:
        async def call_tool(self, name, arguments):
            calls.append(name)
            assert name == "preview_order"
            assert arguments == {}

            with get_session_factory().begin() as session:
                preview = preview_order(session, user_id)

            return SimpleNamespace(
                is_error=False,
                structured_content=preview.model_dump(mode="json"),
            )

    @asynccontextmanager
    async def connector(*args, **kwargs):
        yield (
            PreviewClient(),
            {
                "preview_order": ToolSpec(
                    name="preview_order",
                    description="Preview checkout",
                    input_schema={
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                    },
                )
            },
        )

    result = asyncio.run(
        run_turn(
            lease,
            connector=connector,
            model_factory=forbidden_model_factory,
        )
    )

    assert result.status == "COMPLETED"
    assert result.kind == "CHECKOUT_PREVIEW"
    assert result.payload["cart"]["total_paise"] == 12500
    assert "confirmation_id" not in result.payload
    assert calls == ["preview_order"]

    with get_session_factory().begin() as session:
        turn = session.get(GenieTurn, lease.turn_id)
        assert turn.model_provider is None
        assert turn.action == "PREVIEW_CHECKOUT"

        checkout = session.get(
            GenieCheckout,
            UUID(result.payload["checkout_id"]),
        )

        assert checkout.status == "AWAITING_CONFIRMATION"

        if old_checkout_id is not None:
            old = session.get(GenieCheckout, old_checkout_id)
            assert old.status == "INVALIDATED"

        assert session.scalar(select(Order.id).where(Order.user_id == user_id)) is None


def test_explicit_preview_rejects_confirmation_parameters():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        TurnRequest(
            client_request_id=uuid4(),
            action="PREVIEW_CHECKOUT",
            target_checkout_id=uuid4(),
        )

    with pytest.raises(ValidationError):
        TurnRequest(
            client_request_id=uuid4(),
            action="PREVIEW_CHECKOUT",
            message="Confirm order",
        )


@pytest.mark.parametrize(
    "state",
    ["READY", "RUNNING", "RECONCILIATION_REQUIRED"],
)
def test_interrupted_structured_plan_is_not_replayed(checkout_data, state):
    from backend.genie.intents import IntentPlan
    from backend.genie.plan_state import (
        IntentExecution,
        fail_step,
        start_step,
    )
    from backend.genie.schemas import ConversationContext
    from backend.genie.structured_controller import persist_progress
    from backend.models import GenieConversation

    user_id, _, _, _ = checkout_data

    with get_session_factory().begin() as session:
        conversation_id = create_conversation(session, user_id).id

    lease = start_turn(user_id, conversation_id, "show my cart")

    execution = IntentExecution(
        plan=IntentPlan.model_validate(
            {
                "steps": [
                    {
                        "id": "view",
                        "action": {"kind": "cart.view"},
                    }
                ],
            }
        ),
    )

    if state != "READY":
        execution = start_step(execution, "view")

    if state == "RECONCILIATION_REQUIRED":
        execution = fail_step(
            execution,
            code="UNKNOWN_OUTCOME",
            uncertain=True,
        )

    persist_progress(lease, execution)

    expire_execution(lease)

    recovered = recover_execution(lease)

    assert recovered["status"] == "INTERRUPTED"

    with get_session_factory().begin() as session:
        conversation = session.get(GenieConversation, conversation_id)

        context = ConversationContext.model_validate(conversation.context_state)

        assert context.intent_execution.status == "ABANDONED"
        assert context.intent_execution.pending is None
        assert context.intent_execution.failure_code is None

    assert recover_execution(lease)["replayed"] is True


def test_running_structured_plan_prevents_turn_finalization(checkout_data):
    from backend.genie.agent_loop import AgentResult
    from backend.genie.controller import persist_result
    from backend.genie.intents import IntentPlan
    from backend.genie.plan_state import IntentExecution, start_step
    from backend.genie.structured_controller import persist_progress

    user_id, _, _, _ = checkout_data

    with get_session_factory().begin() as session:
        conversation_id = create_conversation(session, user_id).id

    lease = start_turn(user_id, conversation_id, "show my cart")

    execution = start_step(
        IntentExecution(
            plan=IntentPlan.model_validate(
                {
                    "steps": [
                        {
                            "id": "action",
                            "action": {"kind": "cart.view"},
                        }
                    ],
                }
            )
        ),
        "action",
    )

    persist_progress(lease, execution)

    result = persist_result(
        lease,
        AgentResult(
            kind="EXECUTION_ERROR",
            text="Interrupted graph execution.",
        ),
    )

    assert result.status == "RUNNING"
    assert result.kind == "RECOVERY_REQUIRED"

    expire_execution(lease)
    assert recover_execution(lease)["status"] == "INTERRUPTED"


def make_order_fixture(user_id, dish_id):
    from backend.orders.checkout import place_order

    with get_session_factory().begin() as session:
        add_to_cart(
            session,
            user_id,
            AddToCartRequest(
                dish_id=dish_id,
                quantity=1,
            ),
        )

        preview = preview_order(session, user_id)

        return place_order(
            session,
            user_id,
            preview.confirmation_id,
        ).order_id


def resolve_order_fixture(user_id, conversation_id, message):
    from backend.genie.intent_resolver import resolve_turn
    from backend.genie.order_workflows import prepare_order_request
    from backend.genie.schemas import ConversationContext

    lease = start_turn(user_id, conversation_id, message)

    try:
        resolution = resolve_turn(
            TurnRequest(
                client_request_id=uuid4(),
                message=message,
            ),
            ConversationContext(),
            now=datetime.now(UTC),
        )

        assert resolution.route == "PLAN"

        return prepare_order_request(
            lease,
            resolution.plan,
        )

    finally:
        finish(lease, "Order resolution test")


def test_structured_order_history_is_user_isolated(checkout_data):
    own_user, other_user, dish_id, _ = checkout_data

    own_order = make_order_fixture(own_user, dish_id)
    foreign_order = make_order_fixture(other_user, dish_id)

    with get_session_factory().begin() as session:
        conversation_id = create_conversation(session, own_user).id

    plan, result = resolve_order_fixture(
        own_user,
        conversation_id,
        "show my orders",
    )

    assert plan is None

    rows = result.payload["orders"]

    assert [row["order_id"] for row in rows] == [str(own_order)]
    assert str(foreign_order) not in result.text
    assert "delivery_address" not in rows[0]


def test_structured_foreign_order_target_is_rejected(checkout_data):
    own_user, other_user, dish_id, _ = checkout_data

    foreign_order = make_order_fixture(other_user, dish_id)

    with get_session_factory().begin() as session:
        conversation_id = create_conversation(session, own_user).id

    for operation in ["track", "cancel"]:
        plan, result = resolve_order_fixture(
            own_user,
            conversation_id,
            f"{operation} order {foreign_order}",
        )

        assert plan is None
        assert result.kind == "TOOL_ERROR"
        assert result.payload["error_code"] == "ORDER_NOT_FOUND"

    with get_session_factory().begin() as session:
        assert session.get(Order, foreign_order).status == "PLACED"


def test_structured_ambiguous_cancellation_requires_order_id(checkout_data):
    user_id, _, dish_id, _ = checkout_data

    first = make_order_fixture(user_id, dish_id)
    second = make_order_fixture(user_id, dish_id)

    with get_session_factory().begin() as session:
        conversation_id = create_conversation(session, user_id).id

    plan, result = resolve_order_fixture(
        user_id,
        conversation_id,
        "cancel my order",
    )

    assert plan is None
    assert result.kind == "CLARIFICATION"
    assert str(first) in result.text
    assert str(second) in result.text

    plan, result = resolve_order_fixture(
        user_id,
        conversation_id,
        "cancel my last order",
    )

    assert result is None

    action = plan.steps[0].action

    assert action.target.source == "id"
    assert action.target.value == str(second)

    with get_session_factory().begin() as session:
        assert session.get(Order, first).status == "PLACED"
        assert session.get(Order, second).status == "PLACED"


def test_structured_cancel_question_is_not_authorization(checkout_data):
    user_id, _, dish_id, _ = checkout_data

    make_order_fixture(user_id, dish_id)

    with get_session_factory().begin() as session:
        conversation_id = create_conversation(session, user_id).id

    plan, result = resolve_order_fixture(
        user_id,
        conversation_id,
        "cancel my order?",
    )

    assert plan is None
    assert result.kind == "CLARIFICATION"
