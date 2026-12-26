from uuid import uuid4

from backend.cart.budget_approval import (
    CartChange,
    approve_cart_change,
    quote_cart_change,
)
from backend.cart.schemas import CartConstraints
from backend.cart.service import lock_cart, lock_profile
from backend.db import get_session_factory
from backend.genie.agent_loop import AgentResult
from backend.genie.executor import merge_constraints
from backend.genie.response_signals import (
    AFFIRMATIVE_REPLIES,
    NEGATIVE_REPLIES,
    normalize_reply,
)
from backend.genie.responses import cart_summary, money, tool_error_summary
from backend.genie.schemas import ConversationContext, PendingCartChange
from backend.genie.state import append_locked_event, fenced_turn, renew_lease
from backend.models import GenieTurn
from backend.policies.constraints import PolicyViolation


def save_context(session, lease, conversation, context):
    conversation.context_state = context.model_dump(mode="json")
    conversation.context_version += 1
    renew_lease(session, lease)


def prepare_chat_cart_change(lease, plan, cart):
    if len(plan.steps) not in {1, 2}:
        return None

    action = plan.steps[0].action

    if action.kind not in {"cart.set_quantity", "cart.adjust_quantity"}:
        return None

    if len(plan.steps) == 2 and plan.steps[1].action.kind != "checkout.preview":
        return None

    if action.target.source == "id":
        matches = [item for item in cart.items if item.dish_id == action.target.value]
    elif action.target.source == "context":
        matches = list(cart.items)
    else:
        return None

    if len(matches) != 1:
        return None

    target = matches[0]

    quantity = (
        action.quantity if action.kind == "cart.set_quantity" else target.quantity + action.delta
    )

    if quantity <= target.quantity:
        return None

    if quantity > 100:
        return AgentResult(
            kind="MESSAGE",
            text="A dish quantity cannot exceed 100 portions.",
        )

    try:
        with get_session_factory().begin() as session:
            conversation, turn = fenced_turn(session, lease)
            context = ConversationContext.model_validate(conversation.context_state)

            profile = lock_profile(session, lease.user_id)
            stored_cart, _ = lock_cart(session, lease.user_id)

            constraints = context.constraints or CartConstraints()

            # A valid shared cart approval supersedes an older
            # conversational budget limit.
            if (
                stored_cart is not None
                and stored_cart.approved_budget_paise is not None
                and stored_cart.approved_budget_profile_version == profile.version
                and constraints.budget is not None
                and constraints.budget < cart.budget_paise // 100
            ):
                constraints = constraints.model_copy(update={"budget": cart.budget_paise // 100})

            constraints = merge_constraints(constraints, plan.constraints)

            change = CartChange(
                operation="set_quantity",
                dish_id=target.dish_id,
                quantity=quantity,
                expected_version=cart.version,
                constraints=constraints,
            )

            quote = quote_cart_change(session, lease.user_id, change)

            if quote is None:
                context.constraints = constraints
                save_context(session, lease, conversation, context)
                return None

            context.pending_cart_change = PendingCartChange(
                approval_token=quote.approval_token,
                source_turn_id=turn.id,
                allow_up_to_2000=quote.allow_up_to_2000,
                preview_after=len(plan.steps) == 2,
            )

            context.pending_budget_quote = None
            context.intent_execution = None

            save_context(session, lease, conversation, context)

            text = (
                f"Changing {target.name} to {quantity} portions "
                f"would bring your cart total to {money(quote.proposed_total_paise)}. "
                f"Your current budget is {money(quote.original_budget_paise)}. "
                "Would you like to continue? Reply Yes or No."
            )

            if quote.allow_up_to_2000:
                text += (
                    " You can also reply 'Approve up to 2000' "
                    "to avoid repeated budget approvals within that limit."
                )

            return AgentResult(kind="CLARIFICATION", text=text)

    except PolicyViolation as exc:
        return AgentResult(
            kind="TOOL_ERROR",
            text=tool_error_summary(exc.code),
        )


def resolve_chat_cart_change(lease):
    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)
        context = ConversationContext.model_validate(conversation.context_state)

        pending = context.pending_cart_change

        if pending is None:
            return None, False

        message = normalize_reply(turn.user_message)
        amount_text = message.replace(",", "").replace("\u20b9", "")
        amount_text = amount_text.replace("inr ", "")

        choice = None

        if message in AFFIRMATIVE_REPLIES | {"approve budget", "approve exact"}:
            choice = "exact"

        elif amount_text in {
            "approve up to 2000",
            "approve until 2000",
            "approve up to 2k",
            "approve until 2k",
        }:
            choice = "up_to_2000"

        context.pending_cart_change = None
        context.pending_clarification = None

        save_context(session, lease, conversation, context)

        if message in NEGATIVE_REPLIES | {"decline budget"}:
            return AgentResult(
                kind="MESSAGE",
                text="Budget unchanged. Your cart has not been modified.",
            ), False

        if choice is None:
            return None, False

        if choice == "up_to_2000" and not pending.allow_up_to_2000:
            return AgentResult(
                kind="MESSAGE",
                text="That approval limit is below the proposed total. Please request the change again.",
            ), False

        original = session.get(GenieTurn, pending.source_turn_id)

        if (
            original is None
            or original.status != "COMPLETED"
            or original.conversation_id != conversation.id
            or turn.turn_number != original.turn_number + 1
        ):
            return AgentResult(
                kind="MESSAGE",
                text="That budget quotation is no longer current.",
            ), False

        call_id = str(uuid4())

        append_locked_event(
            session,
            turn,
            "tool_started",
            {
                "call_id": call_id,
                "name": "approve_cart_change",
                "mutating": True,
                "arguments": {"choice": choice},
            },
        )

        try:
            updated = approve_cart_change(
                session,
                lease.user_id,
                pending.approval_token,
                choice,
            )
        except PolicyViolation as exc:
            append_locked_event(
                session,
                turn,
                "tool_failed",
                {
                    "call_id": call_id,
                    "name": "approve_cart_change",
                    "error_code": exc.code,
                    "outcome_unknown": False,
                },
            )

            return AgentResult(
                kind="MESSAGE",
                text="That cart change is no longer valid. Please request it again.",
            ), False

        context.constraints = (context.constraints or CartConstraints()).model_copy(
            update={"budget": updated.budget_paise // 100}
        )

        context.cart_version = updated.version

        data = updated.model_dump(mode="json")

        append_locked_event(
            session,
            turn,
            "tool_completed",
            {
                "call_id": call_id,
                "name": "approve_cart_change",
                "result": data,
            },
        )

        save_context(session, lease, conversation, context)

        return AgentResult(
            kind="CART",
            text="Budget approved.\n\n" + cart_summary(data) + "\nNo order has been placed.",
            payload=data,
        ), pending.preview_after
