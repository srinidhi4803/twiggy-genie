from datetime import timedelta

from backend.cart.schemas import CartConstraints
from backend.cart.service import authorize_order_budget, view_cart
from backend.catalogue.search import eligible_candidates
from backend.db import get_session_factory
from backend.genie.intents import CartAddAction, DiscoveryAction
from backend.genie.plan_actions import compile_discovery
from backend.genie.plan_state import (
    ChoiceReply,
    EntityOption,
    IntentExecution,
    PendingInteraction,
    StepReceipt,
    abandon_plan,
    complete_step,
    offer_interaction,
    resolve_choice,
    start_step,
)
from backend.genie.response_signals import (
    AFFIRMATIVE_REPLIES,
    NEGATIVE_REPLIES,
    normalize_reply,
)
from backend.genie.schemas import ConversationContext, PendingBudgetQuote
from backend.genie.state import database_now, fenced_turn, renew_lease
from backend.models import GenieTurn
from backend.policies.profile import get_user_profile


def probe_budget_quote(lease, execution):
    """Check whether the original order is blocked only by its budget."""

    steps = execution.plan.steps

    if (
        execution.status != "RUNNING"
        or execution.receipts
        or len(steps) not in {2, 3}
        or not isinstance(steps[0].action, DiscoveryAction)
        or not isinstance(steps[1].action, CartAddAction)
        or steps[1].action.target.from_step != steps[0].id
    ):
        return None

    if len(steps) == 3 and steps[2].action.kind != "checkout.preview":
        return None

    filters = compile_discovery(IntentExecution(plan=execution.plan))

    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        if (
            context.intent_execution is None
            or context.intent_execution.id != execution.id
            or context.intent_execution.status != "RUNNING"
        ):
            return None

        cart = view_cart(session, lease.user_id)

        # Do not calculate a partial quotation for an existing cart.
        if cart.items:
            return None

        profile = get_user_profile(session, lease.user_id)

        # Internal price quotation only. No MCP caller can request
        # price_quote=True. All non-budget constraints remain active.
        candidates, _ = eligible_candidates(
            session,
            lease.user_id,
            filters.model_copy(update={"sort": "price"}),
            price_quote=True,
        )

        if not candidates:
            return None

        candidate = candidates[0]
        dish = candidate.dish

        effective_budget = min(
            cart.budget_paise,
            filters.budget * 100 if filters.budget is not None else cart.budget_paise,
        )

        if dish.line_total_paise <= effective_budget:
            return None

        proposed_budget = (dish.line_total_paise + 99) // 100

        label = f"{dish.name[:80]} from {candidate.restaurant.name[:60]}"

        quote = PendingBudgetQuote(
            plan=execution.plan,
            option=EntityOption(
                entity="dish",
                resource_id=dish.id,
                restaurant_id=candidate.restaurant.id,
                label=label,
            ),
            quantity=dish.quantity,
            total_paise=dish.line_total_paise,
            proposed_budget=proposed_budget,
            original_budget_paise=effective_budget,
            cart_version=cart.version,
            profile_version=profile.version,
            source_turn_id=turn.id,
            expires_at=database_now(session) + timedelta(minutes=5),
        )

        renew_lease(session, lease)

        return quote


def create_budget_quote(lease, execution, quote):
    """Persist a verified quotation after the graph has paused."""

    if (
        execution.status != "WAITING_FOR_INPUT"
        or len(execution.receipts) != 1
        or execution.receipts[0].entities
        or not execution.receipts[0].notice
    ):
        return None

    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        cart = view_cart(session, lease.user_id)
        profile = get_user_profile(session, lease.user_id)

        if (
            context.intent_execution is None
            or context.intent_execution.id != execution.id
            or context.intent_execution.status != "WAITING_FOR_INPUT"
            or quote.plan != execution.plan
            or quote.source_turn_id != turn.id
            or quote.cart_version != cart.version
            or quote.profile_version != profile.version
            or database_now(session) >= quote.expires_at
            or cart.items
        ):
            return None

        context.intent_execution = abandon_plan(execution)
        context.pending_budget_quote = quote

        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1

        renew_lease(session, lease)

        return quote


def resolve_budget_quote(lease):
    """Consume a fresh, explicit budget approval exactly once."""

    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        quote = context.pending_budget_quote

        if quote is None:
            return None, None

        message = normalize_reply(turn.user_message)

        approval = turn.action == "MESSAGE" and message in AFFIRMATIVE_REPLIES | {
            "approve budget",
            "yes, approve budget",
            f"approve budget {quote.proposed_budget}",
            f"approve budget inr {quote.proposed_budget}",
        }

        refusal = message in NEGATIVE_REPLIES | {"decline budget"}

        # All replies consume or supersede the previous quotation.
        context.pending_budget_quote = None
        context.pending_clarification = None

        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1

        renew_lease(session, lease)

        if refusal:
            return None, "Budget unchanged. No order has been placed."

        if not approval:
            return None, None

        now = database_now(session)
        original_turn = session.get(GenieTurn, quote.source_turn_id)
        profile = get_user_profile(session, lease.user_id)
        cart = view_cart(session, lease.user_id)

        if (
            original_turn is None
            or original_turn.status != "COMPLETED"
            or original_turn.conversation_id != conversation.id
            or turn.turn_number != original_turn.turn_number + 1
            or now >= quote.expires_at
            or profile.version != quote.profile_version
            or cart.version != quote.cart_version
            or cart.items
        ):
            return None, (
                "That price quotation is no longer current. Please request a fresh quotation."
            )

        updated = authorize_order_budget(
            session,
            lease.user_id,
            quote.proposed_budget,
            quote.cart_version,
        )

        constraints = context.constraints or CartConstraints()

        context.constraints = constraints.model_copy(update={"budget": quote.proposed_budget})

        context.cart_version = updated.version

        plan = quote.plan.model_copy(
            update={
                "constraints": quote.plan.constraints.model_copy(
                    update={"budget": quote.proposed_budget}
                )
            }
        )

        execution = IntentExecution(
            plan=plan,
            require_explicit_selection=True,
        )

        discovery_id = plan.steps[0].id

        execution = complete_step(
            start_step(execution, discovery_id),
            StepReceipt(
                step_id=discovery_id,
                entities=[quote.option],
                requires_selection=True,
            ),
        )

        # Resume the exact quoted dish, not an arbitrary substitute.
        interaction = PendingInteraction(
            kind="choice",
            question="Budget-approved catalogue selection",
            resume_plan=True,
            options=[quote.option],
            cart_version=updated.version,
            expires_at=quote.expires_at,
        )

        execution = offer_interaction(execution, interaction)

        execution = resolve_choice(
            execution,
            ChoiceReply(
                interaction_id=interaction.id,
                ordinal=1,
            ),
            cart_version=updated.version,
            now=now,
        )

        context.intent_execution = execution

        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1

        renew_lease(session, lease)

        return execution, None
