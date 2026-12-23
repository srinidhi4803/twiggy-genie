from datetime import datetime
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from backend.genie.intents import Contract, DiscoveryAction, IntentPlan, IntentStep, StepId

PlanStatus = Literal[
    "READY",
    "RUNNING",
    "WAITING_FOR_INPUT",
    "REPLAN_REQUIRED",
    "COMPLETED",
    "FAILED",
    "RECONCILIATION_REQUIRED",
    "ABANDONED",
]


class PlanTransitionError(RuntimeError):
    """An invalid state transition or stale interaction."""


class EntityOption(Contract):
    """A compact reference to an authoritative result."""

    entity: Literal["dish", "restaurant", "order"]
    resource_id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=200)
    restaurant_id: str | None = Field(default=None, min_length=1, max_length=16)


class PendingInteraction(Contract):
    id: UUID = Field(default_factory=uuid4)

    kind: Literal["choice", "clarification"]
    resume_plan: bool = True

    question: str = Field(min_length=1, max_length=500)
    options: list[EntityOption] = Field(default_factory=list, max_length=10)

    cart_version: int = Field(strict=True, ge=0)
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        if self.kind == "choice" and not self.options:
            raise ValueError("Choice requires options")

        if self.kind == "clarification" and self.options:
            raise ValueError("Clarification cannot contain options")

        keys = {(option.entity, option.resource_id) for option in self.options}

        if len(keys) != len(self.options):
            raise ValueError("Duplicate offered option")

        return self


class StepReceipt(Contract):
    """Persisted progress, not a substitute for the tool audit journal."""

    step_id: StepId
    notice: str | None = Field(default=None, max_length=500)
    requires_selection: bool = False

    entities: list[EntityOption] = Field(default_factory=list, max_length=100)

    cart_version: int | None = Field(default=None, strict=True, ge=0)


class ChoiceReply(Contract):
    interaction_id: UUID
    ordinal: int = Field(strict=True, ge=1, le=10)


class ClarificationReply(Contract):
    interaction_id: UUID
    answer: str = Field(min_length=1, max_length=4000)


class IntentExecution(Contract):
    id: UUID = Field(default_factory=uuid4)
    plan: IntentPlan
    require_explicit_selection: bool = False
    required_cart_version: int | None = Field(default=None, strict=True, ge=0)

    status: PlanStatus = "READY"

    receipts: list[StepReceipt] = Field(default_factory=list, max_length=12)

    pending: PendingInteraction | None = None
    selected_option: EntityOption | None = None
    selected_cart_version: int | None = Field(default=None, strict=True, ge=0)
    selected_expires_at: AwareDatetime | None = None

    clarification_answer: str | None = Field(default=None, min_length=1, max_length=4000)

    failure_code: str | None = Field(default=None, min_length=1, max_length=100)

    @property
    def cursor(self) -> int:
        return len(self.receipts)

    @property
    def current_step(self) -> IntentStep | None:
        if self.cursor >= len(self.plan.steps):
            return None

        return self.plan.steps[self.cursor]

    @model_validator(mode="after")
    def validate_progress(self) -> Self:
        if len(self.receipts) > len(self.plan.steps):
            raise ValueError("Progress exceeds plan length")

        for receipt, step in zip(self.receipts, self.plan.steps, strict=False):
            if receipt.step_id != step.id:
                raise ValueError("Receipts must follow plan order")

            if any(entity.entity not in step.produced_entities for entity in receipt.entities):
                raise ValueError("Receipt contains incompatible entities")

        if self.status == "COMPLETED" and self.current_step is not None:
            raise ValueError("Completed plan contains unfinished steps")

        if (
            self.status
            in {
                "READY",
                "RUNNING",
                "FAILED",
                "RECONCILIATION_REQUIRED",
            }
            and self.current_step is None
        ):
            raise ValueError("Active plan requires an unfinished step")

        if (self.status == "WAITING_FOR_INPUT") != (self.pending is not None):
            raise ValueError("Pending interaction state is inconsistent")

        if (
            self.status not in {"READY", "RUNNING", "REPLAN_REQUIRED"}
            and self.selected_option is not None
        ):
            raise ValueError("Selection cannot exist in this state")

        if (self.selected_option is None) != (self.selected_cart_version is None):
            raise ValueError("Selection cart version is inconsistent")

        if self.selected_expires_at is not None and self.selected_option is None:
            raise ValueError("Selection expiry requires a selected option")

        if self.clarification_answer is not None and self.status != "REPLAN_REQUIRED":
            raise ValueError("Clarification requires replanning")

        failure_states = {
            "FAILED",
            "RECONCILIATION_REQUIRED",
        }

        if (self.status in failure_states) != (self.failure_code is not None):
            raise ValueError("Failure state is inconsistent")

        return self


def evolve(
    execution: IntentExecution,
    **changes,
) -> IntentExecution:
    """Create a newly validated state without editing the input."""

    return IntentExecution.model_validate(
        {
            **execution.model_dump(),
            **changes,
        }
    )


def require_status(
    execution: IntentExecution,
    *allowed: PlanStatus,
) -> None:
    if execution.status not in allowed:
        raise PlanTransitionError(f"Invalid transition from {execution.status}")


def start_step(
    execution: IntentExecution,
    step_id: str,
) -> IntentExecution:
    require_status(execution, "READY")

    if execution.current_step is None or execution.current_step.id != step_id:
        raise PlanTransitionError("Unexpected execution step")

    return evolve(execution, status="RUNNING")


def complete_step(
    execution: IntentExecution,
    receipt: StepReceipt,
) -> IntentExecution:
    require_status(execution, "RUNNING")

    if execution.current_step is None or execution.current_step.id != receipt.step_id:
        raise PlanTransitionError("Unexpected step receipt")

    receipts = [*execution.receipts, receipt]

    return evolve(
        execution,
        receipts=receipts,
        status=("COMPLETED" if len(receipts) == len(execution.plan.steps) else "READY"),
        selected_option=None,
        selected_cart_version=None,
        selected_expires_at=None,
    )


def offer_interaction(
    execution: IntentExecution,
    interaction: PendingInteraction,
) -> IntentExecution:
    # Can pause before an unresolved step, or offer choices
    # after a completed discovery plan.
    require_status(execution, "READY", "COMPLETED")

    return evolve(
        execution,
        status="WAITING_FOR_INPUT",
        pending=interaction,
        selected_option=None,
        selected_cart_version=None,
        selected_expires_at=None,
    )


def validate_interaction(
    execution: IntentExecution,
    interaction_id: UUID,
    cart_version: int,
    now: datetime,
) -> PendingInteraction:
    require_status(execution, "WAITING_FOR_INPUT")

    pending = execution.pending

    if pending is None or pending.id != interaction_id:
        raise PlanTransitionError("Interaction is stale or unknown")

    if now >= pending.expires_at:
        raise PlanTransitionError("Interaction has expired")

    if cart_version != pending.cart_version:
        raise PlanTransitionError("Cart changed after options were shown")

    return pending


def resolve_choice(
    execution: IntentExecution,
    reply: ChoiceReply,
    *,
    cart_version: int,
    now: datetime,
) -> IntentExecution:
    pending = validate_interaction(
        execution,
        reply.interaction_id,
        cart_version,
        now,
    )

    if pending.kind != "choice":
        raise PlanTransitionError("Expected clarification, not selection")

    if reply.ordinal > len(pending.options):
        raise PlanTransitionError("Selected option does not exist")

    selected = pending.options[reply.ordinal - 1]

    return evolve(
        execution,
        pending=None,
        selected_option=selected,
        selected_cart_version=pending.cart_version,
        selected_expires_at=pending.expires_at,
        status=(
            "READY"
            if execution.current_step is not None and pending.resume_plan
            else "REPLAN_REQUIRED"
        ),
    )


def resolve_clarification(
    execution: IntentExecution,
    reply: ClarificationReply,
    *,
    cart_version: int,
    now: datetime,
) -> IntentExecution:
    pending = validate_interaction(
        execution,
        reply.interaction_id,
        cart_version,
        now,
    )

    if pending.kind != "clarification":
        raise PlanTransitionError("Expected selection, not clarification")

    # A clarification may change the intent or its constraints.
    # Do not blindly resume the original action plan.
    return evolve(
        execution,
        pending=None,
        clarification_answer=reply.answer,
        status="REPLAN_REQUIRED",
    )


def fail_step(
    execution: IntentExecution,
    *,
    code: str,
    uncertain: bool,
) -> IntentExecution:
    require_status(execution, "RUNNING")

    return evolve(
        execution,
        status=("RECONCILIATION_REQUIRED" if uncertain else "FAILED"),
        failure_code=code,
        selected_option=None,
        selected_cart_version=None,
        selected_expires_at=None,
    )


def abandon_plan(
    execution: IntentExecution,
) -> IntentExecution:
    require_status(
        execution,
        "READY",
        "WAITING_FOR_INPUT",
        "REPLAN_REQUIRED",
    )

    return evolve(
        execution,
        status="ABANDONED",
        pending=None,
        selected_option=None,
        selected_cart_version=None,
        selected_expires_at=None,
        clarification_answer=None,
    )


def selected_add_execution(
    previous: IntentExecution,
    *,
    quantity: int,
    cart_version: int,
    now: datetime,
) -> IntentExecution:
    """Continue from an actual, explicitly selected catalogue result."""

    require_status(previous, "REPLAN_REQUIRED")

    selected = previous.selected_option

    if (
        selected is None
        or selected.entity != "dish"
        or selected.restaurant_id is None
        or previous.selected_expires_at is None
        or now >= previous.selected_expires_at
        or previous.selected_cart_version != cart_version
    ):
        raise PlanTransitionError("Selected dish is stale or unavailable")

    sources = [
        (step, receipt)
        for step, receipt in zip(
            previous.plan.steps,
            previous.receipts,
            strict=False,
        )
        if isinstance(step.action, DiscoveryAction) and selected in receipt.entities
    ]

    if len(sources) != 1:
        raise PlanTransitionError("Selection lacks an unambiguous discovery receipt")

    source, receipt = sources[0]

    plan = IntentPlan.model_validate(
        {
            "constraints": previous.plan.constraints.model_dump(),
            "steps": [
                {
                    "id": "selected_discovery",
                    "action": source.action.model_dump(),
                },
                {
                    "id": "add_selected",
                    "depends_on": ["selected_discovery"],
                    "action": {
                        "kind": "cart.add",
                        "target": {
                            "source": "step_result",
                            "from_step": "selected_discovery",
                        },
                        "quantity": quantity,
                    },
                },
            ],
        }
    )

    # Carry forward an actual receipt, not a new or fabricated search.
    selected_receipt = StepReceipt.model_validate(
        {
            **receipt.model_dump(),
            "step_id": "selected_discovery",
            "entities": [selected.model_dump()],
            "requires_selection": True,
        }
    )

    return IntentExecution(
        plan=plan,
        receipts=[selected_receipt],
        selected_option=selected,
        selected_cart_version=cart_version,
        selected_expires_at=previous.selected_expires_at,
        require_explicit_selection=True,
    )
