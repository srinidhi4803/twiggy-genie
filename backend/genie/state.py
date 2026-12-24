from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.genie.privacy import sanitize_event_payload
from backend.genie.schemas import (
    ConversationContext,
    EventType,
    TurnRequest,
    UsageMetrics,
)
from backend.models import (
    GenieConversation,
    GenieEvent,
    GenieTurn,
    User,
)

LEASE_DURATION = timedelta(seconds=90)


class GenieError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)

        self.code = code
        self.message = message


@dataclass(frozen=True)
class TurnLease:
    user_id: UUID
    conversation_id: UUID
    turn_id: UUID
    execution_id: UUID


@dataclass(frozen=True)
class TurnClaim:
    turn_id: UUID
    status: str
    replayed: bool
    lease: TurnLease | None


def database_now(session: Session) -> datetime:
    return session.scalar(select(func.clock_timestamp()))


def lock_user(session: Session, user_id: UUID):
    found = session.scalar(
        select(User.id)
        .where(
            User.id == user_id,
            User.is_active.is_(True),
        )
        .with_for_update(key_share=True)
    )

    if found is None:
        raise GenieError(
            "USER_NOT_FOUND",
            "Active user not found",
        )


def owned_conversation(
    session: Session,
    user_id: UUID,
    conversation_id: UUID,
    *,
    lock=False,
) -> GenieConversation:
    statement = select(GenieConversation).where(
        GenieConversation.id == conversation_id,
        GenieConversation.user_id == user_id,
    )

    if lock:
        statement = statement.with_for_update()

    conversation = session.scalar(statement)

    if conversation is None:
        raise GenieError(
            "CONVERSATION_NOT_FOUND",
            "Conversation not found",
        )

    return conversation


def create_conversation(
    session: Session,
    user_id: UUID,
) -> GenieConversation:
    lock_user(session, user_id)

    conversation = GenieConversation(user_id=user_id)

    session.add(conversation)
    session.flush()

    return conversation


def list_conversations(
    session: Session,
    user_id: UUID,
    *,
    limit: int = 50,
):
    return session.scalars(
        select(GenieConversation)
        .where(
            GenieConversation.user_id == user_id,
            GenieConversation.archived_at.is_(None),
        )
        .order_by(
            GenieConversation.updated_at.desc(),
            GenieConversation.id,
        )
        .limit(min(max(limit, 1), 100))
    ).all()


def owned_turn(
    session: Session,
    user_id: UUID,
    conversation_id: UUID,
    turn_id: UUID,
    *,
    lock=False,
) -> GenieTurn:
    statement = select(GenieTurn).where(
        GenieTurn.id == turn_id,
        GenieTurn.user_id == user_id,
        GenieTurn.conversation_id == conversation_id,
    )

    if lock:
        statement = statement.with_for_update()

    turn = session.scalar(statement)

    if turn is None:
        raise GenieError("TURN_NOT_FOUND", "Turn not found")

    return turn


def read_turns(
    session: Session,
    user_id: UUID,
    conversation_id: UUID,
    *,
    limit: int = 50,
):
    owned_conversation(session, user_id, conversation_id)

    rows = session.scalars(
        select(GenieTurn)
        .where(
            GenieTurn.conversation_id == conversation_id,
            GenieTurn.user_id == user_id,
        )
        .order_by(GenieTurn.turn_number.desc())
        .limit(min(max(limit, 1), 100))
    ).all()

    return list(reversed(rows))


def read_events(
    session: Session,
    user_id: UUID,
    conversation_id: UUID,
    turn_id: UUID,
    *,
    after_sequence: int = 0,
):
    owned_turn(session, user_id, conversation_id, turn_id)

    return session.scalars(
        select(GenieEvent)
        .where(
            GenieEvent.turn_id == turn_id,
            GenieEvent.sequence > after_sequence,
        )
        .order_by(GenieEvent.sequence)
    ).all()


def append_locked_event(
    session: Session,
    turn: GenieTurn,
    event_type: EventType,
    payload: dict,
) -> GenieEvent:
    event = GenieEvent(
        turn_id=turn.id,
        sequence=turn.next_event_sequence,
        event_type=event_type,
        payload=sanitize_event_payload(payload),
    )

    turn.next_event_sequence += 1

    session.add(event)
    session.flush()

    return event


def unresolved_mutations(session: Session, turn: GenieTurn) -> set[str]:
    events = session.scalars(
        select(GenieEvent)
        .where(
            GenieEvent.turn_id == turn.id,
            GenieEvent.event_type.in_(
                [
                    "tool_started",
                    "tool_completed",
                    "tool_failed",
                ]
            ),
        )
        .order_by(GenieEvent.sequence)
    ).all()

    pending = set()

    for event in events:
        payload = event.payload

        call_id = payload.get(
            "call_id",
            f"unknown-{event.sequence}",
        )

        if event.event_type == "tool_started":
            if payload.get("mutating") is not False:
                pending.add(call_id)

        elif event.event_type == "tool_completed" or (
            payload.get("outcome_unknown") is False or payload.get("reconciled") is True
        ):
            pending.discard(call_id)

    return pending


def interrupt_expired_turn(
    session: Session,
    turn: GenieTurn,
    now: datetime,
):
    if unresolved_mutations(session, turn):
        raise GenieError(
            "TURN_RECOVERY_REQUIRED",
            "A previous commerce operation requires reconciliation",
        )

    append_locked_event(
        session,
        turn,
        "turn_interrupted",
        {"reason": "EXECUTION_LEASE_EXPIRED"},
    )

    turn.status = "INTERRUPTED"
    turn.finished_at = now
    turn.lease_expires_at = None

    session.flush()


def begin_turn(
    session: Session,
    user_id: UUID,
    conversation_id: UUID,
    request: TurnRequest,
) -> TurnClaim:
    # Lock order: user, conversation, turn.
    lock_user(session, user_id)

    conversation = owned_conversation(
        session,
        user_id,
        conversation_id,
        lock=True,
    )

    now = database_now(session)

    existing = session.scalar(
        select(GenieTurn)
        .where(
            GenieTurn.conversation_id == conversation_id,
            GenieTurn.client_request_id == request.client_request_id,
        )
        .with_for_update()
    )

    if existing is not None:
        if (
            existing.action != request.action
            or existing.user_message != request.message
            or existing.target_checkout_id != request.target_checkout_id
        ):
            raise GenieError(
                "REQUEST_ID_CONFLICT",
                "Request ID was already used for a different input",
            )

        if existing.status == "RUNNING" and existing.lease_expires_at <= now:
            interrupt_expired_turn(session, existing, now)

        return TurnClaim(
            turn_id=existing.id,
            status=existing.status,
            replayed=True,
            lease=None,
        )

    if conversation.archived_at is not None:
        raise GenieError(
            "CONVERSATION_ARCHIVED",
            "Archived conversation cannot accept new turns",
        )

    active = session.scalar(
        select(GenieTurn)
        .where(
            GenieTurn.user_id == user_id,
            GenieTurn.status == "RUNNING",
        )
        .with_for_update()
    )

    if active is not None:
        if active.lease_expires_at > now:
            raise GenieError(
                "TURN_IN_PROGRESS",
                "Another conversation turn is already running",
            )

        interrupt_expired_turn(session, active, now)

    turn = GenieTurn(
        conversation_id=conversation_id,
        user_id=user_id,
        client_request_id=request.client_request_id,
        action=request.action,
        user_message=request.message,
        target_checkout_id=request.target_checkout_id,
        turn_number=conversation.next_turn_number,
        status="RUNNING",
        execution_id=uuid4(),
        lease_expires_at=now + LEASE_DURATION,
        created_at=now,
    )

    conversation.next_turn_number += 1
    conversation.updated_at = now

    if (
        turn.turn_number == 1
        and request.message is not None
        and conversation.title == "New conversation"
    ):
        conversation.title = request.message[:120]

    session.add(turn)
    session.flush()

    append_locked_event(
        session,
        turn,
        "turn_started",
        {
            "turn_number": turn.turn_number,
            "action": turn.action,
        },
    )

    return TurnClaim(
        turn_id=turn.id,
        status=turn.status,
        replayed=False,
        lease=TurnLease(
            user_id=user_id,
            conversation_id=conversation_id,
            turn_id=turn.id,
            execution_id=turn.execution_id,
        ),
    )


def fenced_turn(
    session: Session,
    lease: TurnLease,
) -> tuple[GenieConversation, GenieTurn]:
    lock_user(session, lease.user_id)

    conversation = owned_conversation(
        session,
        lease.user_id,
        lease.conversation_id,
        lock=True,
    )

    turn = owned_turn(
        session,
        lease.user_id,
        lease.conversation_id,
        lease.turn_id,
        lock=True,
    )

    now = database_now(session)

    if (
        turn.status != "RUNNING"
        or turn.execution_id != lease.execution_id
        or turn.lease_expires_at is None
        or turn.lease_expires_at <= now
    ):
        raise GenieError(
            "EXECUTION_LEASE_LOST",
            "This turn is no longer authorized to execute",
        )

    return conversation, turn


def renew_lease(
    session: Session,
    lease: TurnLease,
) -> datetime:
    _, turn = fenced_turn(session, lease)

    turn.lease_expires_at = database_now(session) + LEASE_DURATION

    session.flush()

    return turn.lease_expires_at


def append_event(
    session: Session,
    lease: TurnLease,
    event_type: EventType,
    payload: dict,
) -> GenieEvent:
    _, turn = fenced_turn(session, lease)

    if event_type in {
        "tool_started",
        "tool_completed",
        "tool_failed",
    }:
        if not isinstance(payload.get("call_id"), str):
            raise GenieError(
                "INVALID_TOOL_EVENT",
                "Tool events require a call ID",
            )

        if event_type == "tool_started" and not isinstance(payload.get("mutating"), bool):
            raise GenieError(
                "INVALID_TOOL_EVENT",
                "Tool start must declare mutation behavior",
            )

        if event_type == "tool_failed" and not isinstance(payload.get("outcome_unknown"), bool):
            raise GenieError(
                "INVALID_TOOL_EVENT",
                "Tool failure must declare outcome certainty",
            )

    return append_locked_event(
        session,
        turn,
        event_type,
        payload,
    )


def update_context(
    session: Session,
    lease: TurnLease,
    context: ConversationContext,
):
    conversation, _ = fenced_turn(session, lease)

    conversation.context_state = context.model_dump(mode="json")
    conversation.context_version += 1
    conversation.updated_at = database_now(session)

    session.flush()

    return conversation.context_version


def finish_turn(
    session: Session,
    lease: TurnLease,
    *,
    assistant_message: str | None,
    status: Literal["COMPLETED", "FAILED"] = "COMPLETED",
    usage: UsageMetrics | None = None,
    recommendation_ids: list[str] | None = None,
):
    conversation, turn = fenced_turn(session, lease)

    if unresolved_mutations(session, turn):
        raise GenieError(
            "TURN_RECOVERY_REQUIRED",
            "An unresolved commerce operation prevents finalization",
        )

    if status == "COMPLETED" and not (assistant_message and assistant_message.strip()):
        raise GenieError(
            "EMPTY_RESPONSE",
            "Completed turns require an assistant response",
        )

    now = database_now(session)

    turn.assistant_message = assistant_message

    if usage is not None:
        for name, value in usage.model_dump().items():
            setattr(turn, name, value)

    if assistant_message:
        append_locked_event(
            session,
            turn,
            "assistant_message",
            {
                "text": assistant_message,
                **(
                    {"recommendation_ids": recommendation_ids}
                    if recommendation_ids is not None
                    else {}
                ),
            },
        )

    append_locked_event(
        session,
        turn,
        "turn_completed" if status == "COMPLETED" else "turn_error",
        {"status": status},
    )

    turn.status = status
    turn.finished_at = now
    turn.lease_expires_at = None

    conversation.updated_at = now

    session.flush()

    return turn
