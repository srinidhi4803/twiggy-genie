import re

from backend.cart.schemas import CartConstraints
from backend.cart.service import authorize_order_budget
from backend.db import get_session_factory
from backend.genie.intent_authority import (
    CONDITIONAL,
    LIMIT_PATTERN,
    NEGATED_COMMAND,
    extract_limits,
    extract_rating_floor,
)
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


def explicit_prompt_budget(message):
    """Recognize a customer-specified total cap, not a model suggestion."""

    value = normalize_message(message or "")

    if CONDITIONAL.search(value) or set(NEGATED_COMMAND.findall(value)) & {
        "order",
        "ordering",
        "add",
        "adding",
    }:
        return None

    _, limit_text, invalid_rating = extract_rating_floor(value)

    if invalid_rating:
        return None

    budget, _, _ = extract_limits(limit_text)

    if budget is None or not 1 <= budget <= 21_474_836:
        return None

    totals = set()

    for match in LIMIT_PATTERN.finditer(limit_text):
        unit = match.group(2) or ""

        if (
            match.group(3)
            or unit.startswith(("min", "hour", "hr"))
            or match.group().startswith(("arrive", "delivery in"))
        ):
            continue

        prefix = limit_text[: match.start()]

        if re.search(r"\b(?:not|never|instead of|rather than)\s*$", prefix):
            return None

        tail = limit_text[match.end() :].lstrip()

        if tail and not re.match(
            r"^(?:[,;.!?]|(?:and|with|without|no|that|please|"
            r"arriv\w*|deliver\w*|for\s+(?:the\s+)?(?:whole|entire)\s+order)\b)",
            tail,
        ):
            return None

        amount = match.group(1)

        if not re.fullmatch(
            r"(?:[0-9]{1,8}|[0-9]{1,3}(?:,[0-9]{3}){1,2})",
            amount,
        ):
            return None

        totals.add(int(amount.replace(",", "")))

    return budget if totals == {budget} else None


def authorize_budget_for_turn(lease, expected_version, *, prompt_budget=None):
    try:
        with get_session_factory().begin() as session:
            conversation, turn = fenced_turn(session, lease)

            if turn.action != "MESSAGE":
                raise GenieError("INVALID_BUDGET", "Customer budget approval required")

            budget = (
                requested_order_budget(turn.user_message)
                if prompt_budget is None
                else explicit_prompt_budget(turn.user_message)
            )

            if budget is None or (prompt_budget is not None and budget != prompt_budget):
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
