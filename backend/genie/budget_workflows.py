import re

from backend.cart.schemas import CartConstraints
from backend.cart.service import authorize_order_budget
from backend.db import get_session_factory
from backend.genie.intent_resolver import normalize_message
from backend.genie.plan_state import abandon_plan
from backend.genie.schemas import ConversationContext
from backend.genie.state import GenieError, fenced_turn, renew_lease
from backend.policies.constraints import PolicyViolation

BUDGET_COMMAND = re.compile(
    r"^(?:please\s+)?set\s+(?:my\s+|this\s+)?"
    r"order\s+budget\s+to\s+"
    r"(?:inr\s*|rs\.?\s*|\u20b9\s*)?"
    r"([0-9]+(?:,[0-9]{3})*)\.?$"
)


def requested_order_budget(message):
    match = BUDGET_COMMAND.fullmatch(normalize_message(message or ""))

    if match is None:
        return None

    budget = int(match.group(1).replace(",", ""))

    return budget if 1 <= budget <= 21_474_836 else None


def authorize_budget_for_turn(lease, expected_version):
    try:
        with get_session_factory().begin() as session:
            conversation, turn = fenced_turn(session, lease)

            if turn.action != "MESSAGE":
                raise GenieError("INVALID_BUDGET", "Customer budget approval required")

            budget = requested_order_budget(turn.user_message)

            if budget is None:
                raise GenieError("INVALID_BUDGET", "Explicit order budget required")

            context = ConversationContext.model_validate(conversation.context_state)

            previous = context.intent_execution

            if previous is not None:
                if previous.status in {
                    "READY",
                    "RUNNING",
                    "RECONCILIATION_REQUIRED",
                }:
                    raise GenieError(
                        "TURN_RECOVERY_REQUIRED",
                        "An earlier operation must be resolved",
                    )

                if previous.status in {"WAITING_FOR_INPUT", "REPLAN_REQUIRED"}:
                    context.intent_execution = abandon_plan(previous)

            result = authorize_order_budget(
                session,
                lease.user_id,
                budget,
                expected_version,
            )

            constraints = context.constraints or CartConstraints()

            context.constraints = constraints.model_copy(update={"budget": budget})

            context.cart_version = result.version
            context.last_search = None
            context.last_candidate_ids = []
            context.pending_clarification = None

            conversation.context_state = context.model_dump(mode="json")
            conversation.context_version += 1

            renew_lease(session, lease)

            return result

    except PolicyViolation as error:
        raise GenieError(error.code, error.message) from error
