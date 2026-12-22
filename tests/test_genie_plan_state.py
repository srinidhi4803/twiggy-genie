from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.genie.intents import IntentPlan
from backend.genie.plan_state import (
    ChoiceReply,
    ClarificationReply,
    EntityOption,
    IntentExecution,
    PendingInteraction,
    PlanTransitionError,
    StepReceipt,
    abandon_plan,
    complete_step,
    fail_step,
    offer_interaction,
    resolve_choice,
    resolve_clarification,
    start_step,
)
from backend.genie.schemas import ConversationContext

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def execution():
    plan = IntentPlan.model_validate(
        {
            "steps": [
                {
                    "id": "find",
                    "action": {
                        "kind": "discovery.recommend",
                        "query": "dosa",
                    },
                },
                {
                    "id": "add",
                    "depends_on": ["find"],
                    "action": {
                        "kind": "cart.add",
                        "target": {
                            "source": "step_result",
                            "from_step": "find",
                        },
                    },
                },
                {
                    "id": "review",
                    "depends_on": ["add"],
                    "action": {
                        "kind": "checkout.preview",
                    },
                },
            ],
        }
    )

    return IntentExecution(plan=plan)


def options():
    return [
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
    ]


def after_discovery():
    state = start_step(execution(), "find")

    return complete_step(
        state,
        StepReceipt(
            step_id="find",
            entities=options(),
            cart_version=0,
        ),
    )


def waiting():
    return offer_interaction(
        after_discovery(),
        PendingInteraction(
            kind="choice",
            question="Which dish would you like?",
            options=options(),
            cart_version=0,
            expires_at=NOW + timedelta(minutes=5),
        ),
    )


def test_ordered_execution():
    state = after_discovery()
    assert state.status == "READY"
    assert state.current_step.id == "add"

    state = start_step(state, "add")
    state = complete_step(
        state,
        StepReceipt(step_id="add", cart_version=1),
    )

    state = start_step(state, "review")
    state = complete_step(
        state,
        StepReceipt(step_id="review", cart_version=1),
    )

    assert state.status == "COMPLETED"
    assert state.cursor == 3
    assert state.current_step is None


def test_cannot_skip_step():
    with pytest.raises(PlanTransitionError):
        start_step(execution(), "add")


def test_cannot_restart_running_step():
    state = start_step(execution(), "find")

    with pytest.raises(PlanTransitionError):
        start_step(state, "find")


def test_cannot_reexecute_completed_step():
    with pytest.raises(PlanTransitionError):
        start_step(after_discovery(), "find")


def test_cannot_complete_without_start():
    with pytest.raises(PlanTransitionError):
        complete_step(
            execution(),
            StepReceipt(step_id="find"),
        )


def test_choice_resume_preserves_completed_steps():
    state = waiting()

    result = resolve_choice(
        state,
        ChoiceReply(
            interaction_id=state.pending.id,
            ordinal=2,
        ),
        cart_version=0,
        now=NOW,
    )

    assert result.status == "READY"
    assert result.cursor == 1
    assert result.current_step.id == "add"
    assert result.selected_option.resource_id == "dish-b"
    assert result.pending is None

    # Original state is unchanged.
    assert state.status == "WAITING_FOR_INPUT"


def test_stale_interaction_rejected():
    state = waiting()

    with pytest.raises(PlanTransitionError):
        resolve_choice(
            state,
            ChoiceReply(
                interaction_id=uuid4(),
                ordinal=1,
            ),
            cart_version=0,
            now=NOW,
        )


def test_expired_interaction_rejected():
    state = waiting()

    with pytest.raises(PlanTransitionError):
        resolve_choice(
            state,
            ChoiceReply(
                interaction_id=state.pending.id,
                ordinal=1,
            ),
            cart_version=0,
            now=NOW + timedelta(minutes=6),
        )


def test_cart_change_invalidates_choice():
    state = waiting()

    with pytest.raises(PlanTransitionError):
        resolve_choice(
            state,
            ChoiceReply(
                interaction_id=state.pending.id,
                ordinal=1,
            ),
            cart_version=1,
            now=NOW,
        )


def test_out_of_range_choice_rejected():
    state = waiting()

    with pytest.raises(PlanTransitionError):
        resolve_choice(
            state,
            ChoiceReply(
                interaction_id=state.pending.id,
                ordinal=3,
            ),
            cart_version=0,
            now=NOW,
        )


def test_consumed_selection_cannot_be_reused():
    state = waiting()

    reply = ChoiceReply(
        interaction_id=state.pending.id,
        ordinal=1,
    )

    resumed = resolve_choice(
        state,
        reply,
        cart_version=0,
        now=NOW,
    )

    with pytest.raises(PlanTransitionError):
        resolve_choice(
            resumed,
            reply,
            cart_version=0,
            now=NOW,
        )


def test_clarification_requires_replanning():
    state = offer_interaction(
        execution(),
        PendingInteraction(
            kind="clarification",
            question="Which cuisine do you prefer?",
            cart_version=0,
            expires_at=NOW + timedelta(minutes=5),
        ),
    )

    result = resolve_clarification(
        state,
        ClarificationReply(
            interaction_id=state.pending.id,
            answer="South Indian",
        ),
        cart_version=0,
        now=NOW,
    )

    assert result.status == "REPLAN_REQUIRED"
    assert result.clarification_answer == "South Indian"

    with pytest.raises(PlanTransitionError):
        start_step(result, "find")


def test_known_failure_stops_plan():
    state = start_step(after_discovery(), "add")

    result = fail_step(
        state,
        code="BUDGET_EXCEEDED",
        uncertain=False,
    )

    assert result.status == "FAILED"
    assert result.cursor == 1

    with pytest.raises(PlanTransitionError):
        start_step(result, "add")


def test_uncertain_mutation_cannot_retry():
    state = start_step(after_discovery(), "add")

    result = fail_step(
        state,
        code="MUTATION_OUTCOME_UNKNOWN",
        uncertain=True,
    )

    assert result.status == "RECONCILIATION_REQUIRED"

    with pytest.raises(PlanTransitionError):
        start_step(result, "add")

    with pytest.raises(PlanTransitionError):
        abandon_plan(result)


def test_running_plan_cannot_be_abandoned():
    state = start_step(execution(), "find")

    with pytest.raises(PlanTransitionError):
        abandon_plan(state)


def test_abandon_pending_plan():
    result = abandon_plan(waiting())

    assert result.status == "ABANDONED"
    assert result.pending is None
    assert result.cursor == 1


def test_invalid_progress_rejected():
    original = execution()

    with pytest.raises(ValidationError):
        IntentExecution(
            plan=original.plan,
            receipts=[StepReceipt(step_id="add")],
        )


def test_conversation_state_round_trip():
    context = ConversationContext(
        intent_execution=waiting(),
        cart_version=0,
    )

    restored = ConversationContext.model_validate_json(context.model_dump_json())

    assert restored == context
    assert restored.intent_execution.cursor == 1


def test_existing_context_remains_compatible():
    context = ConversationContext.model_validate(
        {
            "cart_version": 4,
            "last_candidate_ids": ["dish-a"],
        }
    )

    assert context.intent_execution is None
    assert context.cart_version == 4
