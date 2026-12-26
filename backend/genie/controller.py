import asyncio
import json
from dataclasses import dataclass

from backend.config import get_settings
from backend.db import get_session_factory
from backend.genie.agent_loop import AgentResult, run_model_loop
from backend.genie.consent import (
    APPROVAL_PHRASES,
    DECLINE_PHRASES,
    ConsentDecision,
    active_checkout,
    apply_user_consent,
    close_checkout,
    normalized_message,
)
from backend.genie.dispatch import execute_authorized_checkout
from backend.genie.executor import GenieToolExecutor, model_safe_result
from backend.genie.mcp_client import connect_for_turn
from backend.genie.privacy import redact_payload
from backend.genie.prompt import CLARIFICATION_TOOL, SYSTEM_PROMPT
from backend.genie.providers.base import ModelError
from backend.genie.providers.factory import open_model_session
from backend.genie.responses import (
    money,
    order_summary,
    preview_summary,
    tool_error_summary,
)
from backend.genie.schemas import ConversationContext
from backend.genie.state import (
    GenieError,
    TurnLease,
    append_locked_event,
    database_now,
    fenced_turn,
    finish_turn,
    read_turns,
    renew_lease,
    unresolved_mutations,
)
from backend.genie.structured_controller import run_structured_workflow
from backend.models import UserProfile


@dataclass(frozen=True)
class TurnExecution:
    status: str
    kind: str
    text: str
    payload: dict | None = None


def prepare_turn(lease):
    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        message = normalized_message(turn.user_message)

        approval = (
            turn.action
            in {
                "CONFIRM_CHECKOUT",
                "CONFIRM_HIGH_VALUE",
            }
            or message in APPROVAL_PHRASES
        )

        decline = turn.action == "DECLINE_CHECKOUT" or message in DECLINE_PHRASES

        if (
            context.pending_cart_change is not None or context.pending_budget_quote is not None
        ) and turn.action == "MESSAGE":
            # A budget acknowledgement must not be consumed as checkout consent.
            record = active_checkout(session, lease.user_id)

            if record is not None and record.conversation_id == conversation.id:
                if record.status in {"AUTHORIZED", "SUBMITTING", "UNKNOWN"}:
                    raise GenieError(
                        "CHECKOUT_RECOVERY_REQUIRED",
                        "Previous checkout must be resolved first",
                    )

                close_checkout(record, "INVALIDATED", database_now(session))

            consent = ConsentDecision(status="NONE")

        else:
            if context.pending_cart_change is not None:
                context.pending_cart_change = None
                context.pending_clarification = None
                conversation.context_state = context.model_dump(mode="json")
                conversation.context_version += 1

            consent = apply_user_consent(session, lease)

        profile = session.get(UserProfile, lease.user_id)

        if profile is None:
            raise GenieError(
                "PROFILE_NOT_FOUND",
                "User profile is unavailable",
            )

        def safe_text(value):
            text = redact_payload(value or "")

            if profile.address_line:
                text = text.replace(
                    profile.address_line,
                    "[delivery address omitted]",
                )

            return text

        history = []

        for previous in read_turns(
            session,
            lease.user_id,
            lease.conversation_id,
            limit=5,
        ):
            if previous.id == turn.id or previous.status != "COMPLETED":
                continue

            history.append(
                {
                    "user": safe_text(previous.user_message)[:600],
                    "assistant": safe_text(previous.assistant_message)[:800],
                }
            )

        context_data = context.model_dump(mode="json")
        context_data.pop("pending_cart_change", None)
        context_data.pop("pending_allergen_clarification", None)
        context_data["last_candidate_ids"] = context_data["last_candidate_ids"][:15]

        request = {
            "profile": {
                "city": profile.city,
                "diet": profile.diet,
                "allergens_to_avoid": [item.allergen_code for item in profile.allergens],
                "default_budget_inr": (profile.default_budget_paise / 100),
            },
            "context": model_safe_result(context_data),
            "recent_conversation": history,
            "current_request": safe_text(turn.user_message),
        }

        immediate = None

        if (
            context.pending_allergen_clarification is not None
            and turn.action == "PREVIEW_CHECKOUT"
        ):
            immediate = AgentResult(
                kind="CLARIFICATION",
                text="Please specify the allergen to exclude before reviewing this order.",
            )

        elif consent.status == "AWAITING_HIGH_VALUE_CONFIRMATION":
            total = consent.preview["cart"]["total_paise"]

            immediate = AgentResult(
                kind="HIGH_VALUE_CONFIRMATION",
                text=(
                    f"Your order total is {money(total)}. "
                    "Please confirm once more that you want to place "
                    "this high-value order."
                ),
                payload={
                    "checkout_id": str(consent.checkout_id),
                    "total_paise": total,
                },
            )

        elif consent.status == "DECLINED":
            immediate = AgentResult(
                kind="CHECKOUT_DECLINED",
                text=("Checkout cancelled. No order was placed. Your cart is still available."),
            )

        elif consent.status in {"EXPIRED", "INVALIDATED"}:
            if approval or decline:
                immediate = AgentResult(
                    kind="CHECKOUT_STALE",
                    text=(
                        "The earlier checkout preview is no longer valid. "
                        "No new order was placed. "
                        "Please request a fresh preview."
                    ),
                )

        elif consent.status == "NO_PENDING_CHECKOUT" and not context.pending_clarification:
            immediate = AgentResult(
                kind="CLARIFICATION",
                text=("There is no pending order preview. What would you like me to prepare?"),
            )

        return (
            consent,
            immediate,
            json.dumps(
                request,
                ensure_ascii=False,
                allow_nan=False,
            ),
            turn.action,
        )


def refresh_execution(lease):
    with get_session_factory().begin() as session:
        renew_lease(session, lease)


def persist_result(lease, result, usage=None):
    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        graph_unresolved = (
            context.intent_execution is not None
            and context.intent_execution.status in {"RUNNING", "RECONCILIATION_REQUIRED"}
        )

        if (
            result.kind == "RECOVERY_REQUIRED"
            or graph_unresolved
            or unresolved_mutations(session, turn)
        ):
            return TurnExecution(
                status="RUNNING",
                kind="RECOVERY_REQUIRED",
                text=(
                    "An earlier operation needs to be verified. "
                    "It will not be repeated automatically."
                ),
            )

        failed = result.kind in {
            "MODEL_ERROR",
            "EXECUTION_ERROR",
            "LIMIT_REACHED",
        }

        if result.kind == "CLARIFICATION":
            context.pending_clarification = result.text[-500:]

            append_locked_event(
                session,
                turn,
                "clarification_requested",
                {
                    "question": context.pending_clarification,
                },
            )

        elif not failed:
            context.pending_clarification = None

        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1

        status = "FAILED" if failed else "COMPLETED"

        finish_turn(
            session,
            lease,
            assistant_message=result.text,
            status=status,
            usage=usage,
            recommendation_ids=(result.payload or {}).get("recommendation_ids"),
        )

        return TurnExecution(
            status=status,
            kind=result.kind,
            text=result.text,
            payload=result.payload,
        )


def provider_error(exc):
    if exc.code in {
        "MODEL_RATE_LIMIT",
        "MODEL_UNAVAILABLE",
        "MODEL_TIMEOUT",
        "MODEL_CONNECTION_FAILURE",
    }:
        message = (
            "The AI service is temporarily unavailable. "
            "Please check your current cart. "
            "You can use Review checkout without another AI request."
        )
    else:
        message = (
            "I couldn't complete the AI request safely. Please try again after reviewing your cart."
        )

    return AgentResult(
        kind="MODEL_ERROR",
        text=message,
        payload={"error_code": exc.code},
    )


async def run_turn(
    lease: TurnLease,
    *,
    endpoint=None,
    model_factory=None,
    connector=None,
    cipher=None,
    structured_workflows=None,
):
    model_factory = model_factory or open_model_session
    connector = connector or connect_for_turn

    if structured_workflows is None:
        structured_workflows = get_settings().genie_structured_workflows

    result = None
    usage = None

    try:
        consent, result, user_prompt, action = await asyncio.to_thread(
            prepare_turn,
            lease,
        )

        if consent.status == "AUTHORIZED":
            async with connector(
                lease,
                endpoint=endpoint,
            ) as (client, _):
                outcome = await execute_authorized_checkout(
                    lease,
                    client,
                    consent.checkout_id,
                    cipher=cipher,
                )

                if outcome.outcome_unknown:
                    result = AgentResult(
                        kind="RECOVERY_REQUIRED",
                        text="Your order outcome requires verification.",
                    )

                elif outcome.ok:
                    result = AgentResult(
                        kind="ORDER_PLACED",
                        text=(
                            "Your simulated order has been placed.\n\n"
                            + order_summary(outcome.data)
                        ),
                        payload=outcome.data,
                    )

                else:
                    result = AgentResult(
                        kind="TOOL_ERROR",
                        text=tool_error_summary(outcome.error_code),
                    )

        elif result is None:
            async with connector(
                lease,
                endpoint=endpoint,
            ) as (client, specifications):
                executor = GenieToolExecutor(
                    lease,
                    client,
                    specifications,
                )

                if action == "PREVIEW_CHECKOUT":
                    outcome = await executor.execute("preview_order", {})

                    if outcome.outcome_unknown:
                        result = AgentResult(
                            kind="RECOVERY_REQUIRED",
                            text="The checkout preview requires verification.",
                        )
                    elif outcome.ok:
                        result = AgentResult(
                            kind="CHECKOUT_PREVIEW",
                            text=preview_summary(outcome.data),
                            payload=outcome.data,
                        )
                    else:
                        result = AgentResult(
                            kind="TOOL_ERROR",
                            text=tool_error_summary(outcome.error_code),
                        )
                elif structured_workflows:
                    result, usage = await run_structured_workflow(
                        lease,
                        executor,
                        user_prompt,
                        model_factory,
                    )

                else:
                    tools = [
                        *executor.model_tools(),
                        CLARIFICATION_TOOL,
                    ]

                    async with model_factory(
                        system_prompt=SYSTEM_PROMPT,
                        user_prompt=user_prompt,
                        tools=tools,
                    ) as model:

                        async def before_round():
                            await asyncio.to_thread(
                                refresh_execution,
                                lease,
                            )

                        try:
                            result = await run_model_loop(
                                model,
                                executor,
                                before_round=before_round,
                            )

                        except ModelError as exc:
                            result = provider_error(exc)

                        finally:
                            usage = model.usage()

    except ModelError as exc:
        result = provider_error(exc)

    except GenieError as exc:
        if result is None:
            result = AgentResult(
                kind="EXECUTION_ERROR",
                text=(
                    "The current operation could not be authorized. "
                    "Please review the cart or request a fresh preview."
                ),
                payload={"error_code": exc.code},
            )

    except Exception:  # noqa: BLE001 - Fail closed at execution boundary.
        if result is None:
            result = AgentResult(
                kind="EXECUTION_ERROR",
                text=(
                    "The request could not be completed safely. "
                    "Please review your current cart and orders."
                ),
            )

    if result is None:
        result = AgentResult(
            kind="EXECUTION_ERROR",
            text="The request did not complete.",
        )

    try:
        return await asyncio.to_thread(
            persist_result,
            lease,
            result,
            usage,
        )

    except GenieError as exc:
        if exc.code not in {
            "EXECUTION_LEASE_LOST",
            "TURN_RECOVERY_REQUIRED",
        }:
            raise

        return TurnExecution(
            status="RUNNING",
            kind="RECOVERY_REQUIRED",
            text=("The execution was interrupted. Its outcome must be verified before continuing."),
        )
