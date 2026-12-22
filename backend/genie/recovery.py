from uuid import UUID

from sqlalchemy import select

from backend.cart.service import lock_cart, lock_profile
from backend.genie.consent import active_checkout, close_checkout
from backend.genie.executor import model_safe_result
from backend.genie.plan_state import evolve
from backend.genie.schemas import ConversationContext
from backend.genie.state import (
    GenieError,
    append_locked_event,
    database_now,
    interrupt_expired_turn,
    lock_user,
    unresolved_mutations,
)
from backend.models import (
    CheckoutConfirmation,
    GenieConversation,
    GenieEvent,
    GenieTurn,
    Order,
)
from backend.orders.checkout import order_view
from backend.orders.lifecycle import track_order
from backend.policies.constraints import PolicyViolation


def reconciled_failure(session, turn, call_id, name, code):
    append_locked_event(
        session,
        turn,
        "tool_failed",
        {
            "call_id": call_id,
            "name": name,
            "error_code": code,
            "outcome_unknown": True,
            "reconciled": True,
        },
    )


def reconcile_order(session, turn, call_id, context):
    record = active_checkout(session, turn.user_id)

    if (
        record is None
        or record.conversation_id != turn.conversation_id
        or record.status not in {"SUBMITTING", "UNKNOWN"}
    ):
        raise GenieError(
            "RECOVERY_CHECKOUT_MISSING",
            "Interrupted checkout requires investigation",
        )

    approval_turn = (
        record.second_approval_turn_id
        if record.requires_high_value_approval
        else record.first_approval_turn_id
    )

    if approval_turn != turn.id:
        raise GenieError(
            "RECOVERY_CHECKOUT_MISMATCH",
            "Checkout belongs to a different execution",
        )

    # Acquire commerce locks in the same order as normal checkout.
    lock_profile(session, turn.user_id)
    cart, _ = lock_cart(session, turn.user_id)

    confirmation = session.scalar(
        select(CheckoutConfirmation)
        .where(
            CheckoutConfirmation.token_digest == record.confirmation_digest,
            CheckoutConfirmation.user_id == turn.user_id,
        )
        .with_for_update()
    )

    if confirmation is None:
        raise GenieError(
            "RECOVERY_CONFIRMATION_MISSING",
            "Checkout confirmation could not be verified",
        )

    order = session.scalar(
        select(Order)
        .where(
            Order.confirmation_digest == record.confirmation_digest,
            Order.user_id == turn.user_id,
        )
        .with_for_update(read=True)
    )

    now = database_now(session)

    if order is not None:
        data = model_safe_result(order_view(session, order).model_dump(mode="json"))

        close_checkout(record, "PLACED", now)

        context.last_order_id = order.id
        context.cart_version = None
        context.pending_clarification = None

        append_locked_event(
            session,
            turn,
            "tool_completed",
            {
                "call_id": call_id,
                "name": "place_order",
                "result": data,
                "recovered": True,
            },
        )

        append_locked_event(
            session,
            turn,
            "order_placed",
            data,
        )

        return data

    if confirmation.consumed_at is not None:
        raise GenieError(
            "RECOVERY_ORDER_INCONSISTENT",
            "Consumed confirmation has no corresponding order",
        )

    # Fence a delayed checkout request before releasing commerce locks.
    if (
        cart is not None
        and cart.id == confirmation.cart_id
        and cart.version == confirmation.cart_version
    ):
        cart.version += 1

    close_checkout(record, "INVALIDATED", now)
    context.cart_version = None

    reconciled_failure(
        session,
        turn,
        call_id,
        "place_order",
        "ORDER_NOT_PLACED",
    )

    return None


def reconcile_cart(session, turn, call_id, name, context):
    lock_profile(session, turn.user_id)
    cart, _ = lock_cart(session, turn.user_id, create=True)

    # A delayed request carrying an old expected_version must fail.
    cart.version += 1
    context.cart_version = None

    record = active_checkout(session, turn.user_id)

    if record is not None and record.status in {
        "AWAITING_CONFIRMATION",
        "AWAITING_HIGH_VALUE_CONFIRMATION",
        "AUTHORIZED",
    }:
        close_checkout(record, "INVALIDATED", database_now(session))

    reconciled_failure(
        session,
        turn,
        call_id,
        name,
        "CART_REFRESH_REQUIRED",
    )


def reconcile_cancel(session, turn, call_id, arguments, context):
    order_id = UUID(str(arguments["order_id"]))

    try:
        order = track_order(session, turn.user_id, order_id)
    except PolicyViolation as exc:
        if exc.code != "ORDER_NOT_FOUND":
            raise
    else:
        if order.status in {"PLACED", "ACCEPTED"}:
            raise GenieError(
                "RECOVERY_WAIT",
                "Cancellation outcome is not yet stable",
            )

        context.last_order_id = order_id

    reconciled_failure(
        session,
        turn,
        call_id,
        "cancel_order",
        "ORDER_REFRESH_REQUIRED",
    )


def recover_expired_turn(
    session,
    user_id,
    conversation_id,
    turn_id,
):
    lock_user(session, user_id)

    conversation = session.scalar(
        select(GenieConversation)
        .where(
            GenieConversation.id == conversation_id,
            GenieConversation.user_id == user_id,
        )
        .with_for_update()
    )

    turn = session.scalar(
        select(GenieTurn)
        .where(
            GenieTurn.id == turn_id,
            GenieTurn.conversation_id == conversation_id,
            GenieTurn.user_id == user_id,
        )
        .with_for_update()
    )

    if conversation is None or turn is None:
        raise GenieError(
            "TURN_NOT_FOUND",
            "Conversation turn was not found",
        )

    if turn.status != "RUNNING":
        return {
            "turn_id": str(turn.id),
            "status": turn.status,
            "replayed": True,
        }

    now = database_now(session)

    if turn.lease_expires_at > now:
        raise GenieError(
            "TURN_STILL_RUNNING",
            "The current execution has not expired",
        )

    context = ConversationContext.model_validate(conversation.context_state)

    pending = unresolved_mutations(session, turn)

    starts = {
        event.payload["call_id"]: event.payload
        for event in session.scalars(
            select(GenieEvent).where(
                GenieEvent.turn_id == turn.id,
                GenieEvent.event_type == "tool_started",
            )
        )
    }

    recovered_orders = []

    for call_id in pending:
        event = starts.get(call_id)

        if event is None:
            raise GenieError(
                "RECOVERY_EVENT_MISSING",
                "Mutation journal is incomplete",
            )

        name = event["name"]

        if name == "place_order":
            order = reconcile_order(session, turn, call_id, context)

            if order is not None:
                recovered_orders.append(order)

        elif name in {"add_to_cart", "update_cart"}:
            reconcile_cart(session, turn, call_id, name, context)

        elif name == "preview_order":
            reconciled_failure(
                session,
                turn,
                call_id,
                name,
                "NEW_PREVIEW_REQUIRED",
            )

        elif name == "cancel_order":
            reconcile_cancel(
                session,
                turn,
                call_id,
                event.get("arguments", {}),
                context,
            )

        else:
            raise GenieError(
                "RECOVERY_UNSUPPORTED",
                "Mutation requires manual investigation",
            )

    record = active_checkout(session, user_id)

    if (
        record is not None
        and record.status
        in {
            "AWAITING_CONFIRMATION",
            "AWAITING_HIGH_VALUE_CONFIRMATION",
            "AUTHORIZED",
        }
        and turn.id
        in {
            record.preview_turn_id,
            record.first_approval_turn_id,
            record.second_approval_turn_id,
        }
    ):
        close_checkout(record, "INVALIDATED", database_now(session))

    execution = context.intent_execution

    # The existing commerce journal is reconciled above.
    # Discard interrupted graph progress rather than replaying it.
    if execution is not None and execution.status in {
        "READY",
        "RUNNING",
        "WAITING_FOR_INPUT",
        "REPLAN_REQUIRED",
        "RECONCILIATION_REQUIRED",
    }:
        context.intent_execution = evolve(
            execution,
            status="ABANDONED",
            failure_code=None,
            pending=None,
            selected_option=None,
            selected_cart_version=None,
            clarification_answer=None,
        )
        context.pending_clarification = None

    conversation.context_state = context.model_dump(mode="json")
    conversation.context_version += 1
    conversation.updated_at = database_now(session)

    session.flush()

    interrupt_expired_turn(
        session,
        turn,
        database_now(session),
    )

    return {
        "turn_id": str(turn.id),
        "status": turn.status,
        "replayed": False,
        "recovered_orders": recovered_orders,
        "refresh_cart": True,
    }
