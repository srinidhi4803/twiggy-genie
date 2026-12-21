from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete

from backend.db import get_session_factory
from backend.genie.schemas import (
    ConversationContext,
    TurnRequest,
    UsageMetrics,
)
from backend.genie.state import (
    GenieError,
    append_event,
    begin_turn,
    create_conversation,
    finish_turn,
    list_conversations,
    owned_conversation,
    read_events,
    read_turns,
    renew_lease,
    update_context,
)
from backend.models import GenieTurn, User


@pytest.fixture
def users():
    with get_session_factory().begin() as session:
        first = User(is_evaluation=True)
        second = User(is_evaluation=True)

        session.add_all([first, second])
        session.flush()

        ids = first.id, second.id

    try:
        yield ids
    finally:
        with get_session_factory().begin() as session:
            session.execute(delete(User).where(User.id.in_(ids)))


def conversation_for(user_id):
    with get_session_factory().begin() as session:
        return create_conversation(session, user_id).id


def request(message="Find vegetarian lunch"):
    return TurnRequest(
        client_request_id=uuid4(),
        message=message,
    )


def start(user_id, conversation_id, turn_request=None):
    with get_session_factory().begin() as session:
        return begin_turn(
            session,
            user_id,
            conversation_id,
            turn_request or request(),
        )


def test_conversation_ownership(users):
    user_a, user_b = users

    conversation = conversation_for(user_a)

    with get_session_factory()() as session:
        assert len(list_conversations(session, user_a)) == 1
        assert list_conversations(session, user_b) == []

        with pytest.raises(GenieError) as error:
            owned_conversation(
                session,
                user_b,
                conversation,
            )

        assert error.value.code == "CONVERSATION_NOT_FOUND"


def test_duplicate_turn_is_not_reexecuted(users):
    user_id, _ = users

    conversation = conversation_for(user_id)
    turn_request = request()

    first = start(user_id, conversation, turn_request)
    second = start(user_id, conversation, turn_request)

    assert first.lease is not None
    assert second.lease is None
    assert second.replayed
    assert first.turn_id == second.turn_id

    with get_session_factory().begin() as session:
        finish_turn(
            session,
            first.lease,
            assistant_message="Here are your options.",
        )

    completed = start(user_id, conversation, turn_request)

    assert completed.replayed
    assert completed.status == "COMPLETED"
    assert completed.lease is None


def test_request_id_conflict(users):
    user_id, _ = users

    conversation = conversation_for(user_id)
    original = request()

    start(user_id, conversation, original)

    changed = original.model_copy(update={"message": "Place another order"})

    with pytest.raises(GenieError) as error:
        start(user_id, conversation, changed)

    assert error.value.code == "REQUEST_ID_CONFLICT"


def test_concurrent_turns_same_user(users):
    user_id, _ = users

    conversations = [
        conversation_for(user_id),
        conversation_for(user_id),
    ]

    barrier = Barrier(2)

    def worker(conversation_id):
        barrier.wait(timeout=10)

        try:
            start(user_id, conversation_id)
            return "STARTED"
        except GenieError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(worker, conversations))

    assert sorted(results) == [
        "STARTED",
        "TURN_IN_PROGRESS",
    ]


def test_different_users_can_execute_concurrently(users):
    user_a, user_b = users

    first = start(user_a, conversation_for(user_a))
    second = start(user_b, conversation_for(user_b))

    assert first.lease is not None
    assert second.lease is not None


def test_event_journal_context_and_usage(users):
    user_id, other_user = users

    conversation = conversation_for(user_id)
    claim = start(user_id, conversation)

    call_id = str(uuid4())

    with get_session_factory().begin() as session:
        append_event(
            session,
            claim.lease,
            "tool_started",
            {
                "call_id": call_id,
                "name": "preview_order",
                "mutating": True,
            },
        )

        append_event(
            session,
            claim.lease,
            "tool_completed",
            {
                "call_id": call_id,
                "result": {
                    "confirmation_id": "secret-confirmation",
                    "cart": {"total_paise": 12500},
                },
            },
        )

        update_context(
            session,
            claim.lease,
            ConversationContext(
                last_candidate_ids=["D0001", "D0002"],
            ),
        )

        renew_lease(session, claim.lease)

        finish_turn(
            session,
            claim.lease,
            assistant_message="Your cart is ready.",
            usage=UsageMetrics(
                input_tokens=100,
                output_tokens=25,
                cost_microusd=None,
            ),
        )

    with get_session_factory()() as session:
        turns = read_turns(
            session,
            user_id,
            conversation,
        )

        assert len(turns) == 1
        assert turns[0].input_tokens == 100
        assert turns[0].output_tokens == 25
        assert turns[0].cost_microusd is None

        events = read_events(
            session,
            user_id,
            conversation,
            claim.turn_id,
        )

        assert [event.sequence for event in events] == [1, 2, 3, 4, 5]

        assert events[2].payload["result"]["confirmation_id"] == "[REDACTED]"

        stored = owned_conversation(
            session,
            user_id,
            conversation,
        )

        assert stored.context_version == 1

        assert stored.context_state["last_candidate_ids"] == ["D0001", "D0002"]

        with pytest.raises(GenieError):
            read_events(
                session,
                other_user,
                conversation,
                claim.turn_id,
            )


def test_expired_lease_recovery(users):
    user_id, _ = users

    conversation = conversation_for(user_id)

    first = start(user_id, conversation)

    with get_session_factory().begin() as session:
        stored = session.get(GenieTurn, first.turn_id)

        stored.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    second = start(user_id, conversation)

    assert second.turn_id != first.turn_id

    with get_session_factory()() as session:
        stored = session.get(GenieTurn, first.turn_id)

        assert stored.status == "INTERRUPTED"
        assert stored.lease_expires_at is None

    with pytest.raises(GenieError) as error, get_session_factory().begin() as session:
        renew_lease(session, first.lease)

    assert error.value.code == "EXECUTION_LEASE_LOST"


def test_unknown_mutation_blocks_automatic_retry(users):
    user_id, _ = users

    conversation = conversation_for(user_id)

    claim = start(user_id, conversation)

    with get_session_factory().begin() as session:
        append_event(
            session,
            claim.lease,
            "tool_started",
            {
                "call_id": str(uuid4()),
                "name": "add_to_cart",
                "mutating": True,
            },
        )

        stored = session.get(GenieTurn, claim.turn_id)

        stored.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)

    with pytest.raises(GenieError) as error:
        start(user_id, conversation)

    assert error.value.code == "TURN_RECOVERY_REQUIRED"


def test_unresolved_mutation_prevents_completion(users):
    user_id, _ = users

    conversation = conversation_for(user_id)
    claim = start(user_id, conversation)

    with get_session_factory().begin() as session:
        append_event(
            session,
            claim.lease,
            "tool_started",
            {
                "call_id": str(uuid4()),
                "name": "place_order",
                "mutating": True,
            },
        )

    with pytest.raises(GenieError) as error, get_session_factory().begin() as session:
        finish_turn(
            session,
            claim.lease,
            assistant_message="Order placed.",
        )

    assert error.value.code == "TURN_RECOVERY_REQUIRED"
