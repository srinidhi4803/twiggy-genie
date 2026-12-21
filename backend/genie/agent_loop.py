from dataclasses import dataclass

from backend.genie.executor import (
    MUTATING_TOOLS,
    ToolOutcome,
    validate_arguments,
)
from backend.genie.prompt import CLARIFICATION_TOOL
from backend.genie.providers.base import ModelToolResult
from backend.genie.responses import (
    cart_summary,
    catalogue_summary,
    compact_tool_result,
    order_summary,
    preview_summary,
    tool_error_summary,
)
from backend.genie.state import GenieError


@dataclass(frozen=True)
class AgentResult:
    kind: str
    text: str
    payload: dict | None = None


def bounded_arguments(name, arguments):
    result = dict(arguments)

    if name == "search_restaurants":
        result["limit"] = min(result.get("limit") or 3, 3)
        result["dishes_per_restaurant"] = min(
            result.get("dishes_per_restaurant") or 2,
            2,
        )

    elif name == "get_menu":
        filters = dict(result.get("filters") or {})
        filters["limit"] = min(filters.get("limit") or 8, 8)
        result["filters"] = filters

    return result


def finish_from_evidence(text, latest):
    if latest is None:
        return AgentResult(kind="MESSAGE", text=text)

    name, outcome = latest

    if not outcome.ok:
        return AgentResult(
            kind="TOOL_ERROR",
            text=tool_error_summary(outcome.error_code),
        )

    data = outcome.data

    if name in {"search_restaurants", "get_menu"}:
        return AgentResult(
            kind="RECOMMENDATION",
            text=catalogue_summary(name, data),
            payload=data,
        )

    if name in {"view_cart", "add_to_cart", "update_cart"}:
        return AgentResult(
            kind="CART",
            text=cart_summary(data) + "\nNo order has been placed.",
            payload=data,
        )

    if name in {"track_order", "cancel_order"}:
        return AgentResult(
            kind="ORDER_STATUS",
            text=order_summary(data),
            payload=data,
        )

    return AgentResult(kind="MESSAGE", text=text)


async def run_model_loop(
    model,
    executor,
    *,
    before_round=None,
    max_rounds=6,
    max_calls=10,
):
    allowed = {specification.name for specification in executor.model_tools()}

    allowed.add(CLARIFICATION_TOOL.name)

    latest = None
    calls_used = 0

    for _ in range(max_rounds):
        if before_round is not None:
            await before_round()

        reply = await model.next_reply()

        if not reply.calls:
            return finish_from_evidence(
                reply.text or "How can I help you?",
                latest,
            )

        if calls_used + len(reply.calls) > max_calls:
            break

        calls_used += len(reply.calls)

        if any(call.name not in allowed for call in reply.calls):
            return AgentResult(
                kind="TOOL_ERROR",
                text="The requested operation is not authorized.",
            )

        # Prevent a batch of actions from bypassing intermediate checks.
        if len(reply.calls) > 1 and any(
            call.name in MUTATING_TOOLS or call.name == CLARIFICATION_TOOL.name
            for call in reply.calls
        ):
            model.submit_results(
                [
                    ModelToolResult(
                        id=call.id,
                        name=call.name,
                        data={
                            "ok": False,
                            "error_code": "SEQUENTIAL_TOOLS_REQUIRED",
                        },
                    )
                    for call in reply.calls
                ]
            )
            continue

        results = []

        for call in reply.calls:
            if call.name == CLARIFICATION_TOOL.name:
                validate_arguments(
                    CLARIFICATION_TOOL,
                    call.arguments,
                )

                question = call.arguments["question"].strip()

                if question.count("?") > 1:
                    question = "What would you like me to prioritize?"

                if not question.endswith("?"):
                    question += "?"

                if latest is not None:
                    name, last_outcome = latest

                    if last_outcome.ok and name in {
                        "add_to_cart",
                        "update_cart",
                    }:
                        question = cart_summary(last_outcome.data) + "\n\n" + question

                return AgentResult(
                    kind="CLARIFICATION",
                    text=question,
                )

            try:
                outcome = await executor.execute(
                    call.name,
                    bounded_arguments(
                        call.name,
                        call.arguments,
                    ),
                )

            except GenieError as exc:
                if exc.code in {
                    "TURN_RECOVERY_REQUIRED",
                    "EXECUTION_LEASE_LOST",
                }:
                    raise

                latest = (
                    call.name,
                    ToolOutcome(
                        ok=False,
                        error_code=exc.code,
                    ),
                )

                results.append(
                    ModelToolResult(
                        id=call.id,
                        name=call.name,
                        data={
                            "ok": False,
                            "error_code": exc.code,
                        },
                    )
                )
                continue

            latest = (call.name, outcome)

            if outcome.outcome_unknown:
                return AgentResult(
                    kind="RECOVERY_REQUIRED",
                    text=(
                        "The last operation could not be verified. "
                        "I will not retry it automatically."
                    ),
                )

            if outcome.ok and call.name == "preview_order":
                # A preview is a terminal boundary for this turn.
                # Never continue the model loop after creating it.
                return AgentResult(
                    kind="CHECKOUT_PREVIEW",
                    text=preview_summary(outcome.data),
                    payload=outcome.data,
                )

            payload = (
                {
                    "ok": True,
                    "result": compact_tool_result(
                        call.name,
                        outcome.data,
                    ),
                }
                if outcome.ok
                else {
                    "ok": False,
                    "error_code": outcome.error_code,
                }
            )

            results.append(
                ModelToolResult(
                    id=call.id,
                    name=call.name,
                    data=payload,
                )
            )

        model.submit_results(results)

    return AgentResult(
        kind="LIMIT_REACHED",
        text=(
            "I reached the operation limit for this turn. "
            "Please review your latest cart before continuing."
        ),
    )
