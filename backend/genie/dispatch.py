import asyncio
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from sqlalchemy import select

from backend.auth.security import token_digest
from backend.db import get_session_factory
from backend.genie.consent import (
    active_checkout,
    close_checkout,
    require_authorized_checkout,
)
from backend.genie.executor import (
    ToolOutcome,
    model_safe_result,
    rejection_code,
)
from backend.genie.schemas import ConversationContext
from backend.genie.state import (
    LEASE_DURATION,
    GenieError,
    TurnLease,
    append_locked_event,
    database_now,
    fenced_turn,
    unresolved_mutations,
)
from backend.models import GenieConversation, GenieTurn, Order
from backend.orders.checkout import approve_high_value, order_view
from backend.policies.constraints import PolicyViolation


@dataclass(frozen=True)
class DispatchTicket:
    checkout_id: UUID
    call_id: str
    confirmation_id: str = field(repr=False)
    requires_high_value_approval: bool = False


def begin_dispatch(lease, checkout_id, cipher=None):
    with get_session_factory().begin() as session:
        authorization = require_authorized_checkout(
            session,
            lease,
            checkout_id,
            cipher=cipher,
        )

        turn = session.get(GenieTurn, lease.turn_id)

        if unresolved_mutations(session, turn):
            raise GenieError(
                "UNRESOLVED_MUTATION",
                "An earlier tool operation requires reconciliation",
            )

        record = active_checkout(session, lease.user_id)

        if record is None or record.id != checkout_id:
            raise GenieError(
                "CHECKOUT_NOT_AUTHORIZED",
                "Checkout authorization is unavailable",
            )

        ticket = DispatchTicket(
            checkout_id=checkout_id,
            call_id=str(uuid4()),
            confirmation_id=authorization.confirmation_id,
            requires_high_value_approval=(authorization.requires_high_value_approval),
        )

        record.status = "SUBMITTING"
        turn.lease_expires_at = database_now(session) + LEASE_DURATION

        append_locked_event(
            session,
            turn,
            "tool_started",
            {
                "call_id": ticket.call_id,
                "name": "place_order",
                "mutating": True,
                "arguments": {"checkout_id": str(checkout_id)},
            },
        )

        return ticket


def verify_dispatch(session, lease, ticket):
    fenced_turn(session, lease)

    turn = session.get(GenieTurn, lease.turn_id)
    record = active_checkout(session, lease.user_id)

    if (
        record is None
        or record.id != ticket.checkout_id
        or record.conversation_id != lease.conversation_id
        or record.status not in {"SUBMITTING", "UNKNOWN"}
        or record.confirmation_digest != token_digest(ticket.confirmation_id)
        or ticket.call_id not in unresolved_mutations(session, turn)
    ):
        raise GenieError(
            "INVALID_CHECKOUT_DISPATCH",
            "Checkout execution authorization is invalid",
        )

    approval_turn_id = (
        record.second_approval_turn_id
        if record.requires_high_value_approval
        else record.first_approval_turn_id
    )

    if approval_turn_id != lease.turn_id:
        raise GenieError(
            "INVALID_CHECKOUT_DISPATCH",
            "Checkout was not authorized in this turn",
        )

    return turn, record


def perform_high_value_approval(lease, ticket):
    with get_session_factory().begin() as session:
        _, record = verify_dispatch(session, lease, ticket)

        if record.requires_high_value_approval:
            approve_high_value(
                session,
                lease.user_id,
                ticket.confirmation_id,
            )


def resolve_dispatch(
    lease,
    ticket,
    *,
    error_code=None,
    outcome_unknown=False,
):
    with get_session_factory().begin() as session:
        turn, record = verify_dispatch(session, lease, ticket)

        order = session.scalar(
            select(Order)
            .where(
                Order.user_id == lease.user_id,
                Order.confirmation_digest == record.confirmation_digest,
            )
            .with_for_update(read=True)
        )

        now = database_now(session)

        if order is not None:
            result = order_view(session, order)
            data = model_safe_result(result.model_dump(mode="json"))

            close_checkout(record, "PLACED", now)

            conversation = session.get(
                GenieConversation,
                lease.conversation_id,
            )

            context = ConversationContext.model_validate(conversation.context_state)

            context.last_order_id = order.id
            context.cart_version = None
            context.pending_clarification = None

            conversation.context_state = context.model_dump(mode="json")
            conversation.context_version += 1
            conversation.updated_at = now

            append_locked_event(
                session,
                turn,
                "tool_completed",
                {
                    "call_id": ticket.call_id,
                    "name": "place_order",
                    "result": data,
                    "recovered": outcome_unknown,
                },
            )

            append_locked_event(
                session,
                turn,
                "order_placed",
                data,
            )

            return ToolOutcome(ok=True, data=data)

        # An MCP success response is insufficient without a committed order.
        if error_code is None:
            outcome_unknown = True
            error_code = "ORDER_NOT_VERIFIED"

        if outcome_unknown:
            record.status = "UNKNOWN"
        else:
            close_checkout(record, "INVALIDATED", now)

        append_locked_event(
            session,
            turn,
            "tool_failed",
            {
                "call_id": ticket.call_id,
                "name": "place_order",
                "error_code": error_code,
                "outcome_unknown": outcome_unknown,
            },
        )

        return ToolOutcome(
            ok=False,
            error_code=error_code,
            outcome_unknown=outcome_unknown,
        )


async def execute_authorized_checkout(
    lease: TurnLease,
    client,
    checkout_id: UUID,
    *,
    cipher=None,
):
    ticket = await asyncio.to_thread(
        begin_dispatch,
        lease,
        checkout_id,
        cipher,
    )

    if ticket.requires_high_value_approval:
        try:
            await asyncio.to_thread(
                perform_high_value_approval,
                lease,
                ticket,
            )
        except PolicyViolation as exc:
            return await asyncio.to_thread(
                resolve_dispatch,
                lease,
                ticket,
                error_code=exc.code,
            )

    error_code = None
    outcome_unknown = False

    try:
        async with asyncio.timeout(25):
            result = await client.call_tool(
                "place_order",
                {"confirmation_id": ticket.confirmation_id},
            )

        if result.is_error:
            error_code = rejection_code(result)

            if not error_code:
                error_code = "MCP_ORDER_FAILURE"
                outcome_unknown = True

    except Exception:  # noqa: BLE001 - Fail closed at the transport boundary.
        error_code = "MCP_ORDER_OUTCOME_UNKNOWN"
        outcome_unknown = True

    # Never retry automatically. Reconcile against committed database state.
    return await asyncio.to_thread(
        resolve_dispatch,
        lease,
        ticket,
        error_code=error_code,
        outcome_unknown=outcome_unknown,
    )
