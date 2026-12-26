import asyncio
import json
from datetime import timedelta

from sqlalchemy import select

from backend.auth.schemas import ProfileConstraints
from backend.cart.schemas import CartConstraints
from backend.cart.service import view_cart
from backend.config import get_settings
from backend.db import get_session_factory
from backend.genie.agent_loop import AgentResult, finish_from_evidence
from backend.genie.allergy_context import (
    CANCEL_REQUEST,
    QUESTION,
    REFERENCE,
    normalized_answer,
    parse_allergy_answer,
    replace_personal_reference,
)
from backend.genie.budget_quotes import (
    create_budget_quote,
    probe_budget_quote,
    resolve_budget_quote,
)
from backend.genie.budget_workflows import (
    authorize_budget_for_turn,
    explicit_prompt_budget,
    requested_order_budget,
)
from backend.genie.cart_workflows import prepare_relative_swap
from backend.genie.chat_cart_changes import (
    prepare_chat_cart_change,
    resolve_chat_cart_change,
)
from backend.genie.executor import merge_constraints
from backend.genie.intent_authority import authorize_semantic_plan
from backend.genie.intent_compiler import compile_customer_intent, generic_price_discovery
from backend.genie.intent_resolver import IntentResolution, resolve_turn
from backend.genie.menu_workflows import (
    build_menu_plan,
    prepare_named_menu,
    render_named_menu,
)
from backend.genie.order_workflows import prepare_order_request
from backend.genie.plan_actions import CommercePlanDriver
from backend.genie.plan_graph import run_plan
from backend.genie.plan_state import (
    IntentExecution,
    PendingInteraction,
    StepReceipt,
    abandon_plan,
    complete_step,
    offer_interaction,
    resolve_choice,
    start_step,
)
from backend.genie.responses import (
    cart_summary,
    money,
    preview_summary,
    tool_error_summary,
)
from backend.genie.schemas import (
    ConversationContext,
    PendingAllergenClarification,
    TurnRequest,
)
from backend.genie.semantic_intent import interpret_intent
from backend.genie.semantic_interpreter import SemanticRequest, interpret_request
from backend.genie.state import database_now, fenced_turn, renew_lease
from backend.models import Allergen


def read_snapshot(lease):
    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        request = TurnRequest(
            client_request_id=turn.client_request_id,
            message=turn.user_message,
        )

        # Internal authoritative context read, not a commerce mutation.
        cart = view_cart(session, lease.user_id)

        now = database_now(session)

        renew_lease(session, lease)

        allergens = session.scalars(select(Allergen.code)).all()

        return request, context, cart, now, allergens


def persist_progress(lease, execution):
    with get_session_factory().begin() as session:
        conversation, _ = fenced_turn(session, lease)

        # Reload current context to preserve changes made by MCP tools.
        context = ConversationContext.model_validate(conversation.context_state)

        context.intent_execution = execution

        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1

        renew_lease(session, lease)


def persist_allergen_clarification(lease, pending, exclusions=()):
    """Update only the slot and restrictive conversation constraints under the turn fence."""
    with get_session_factory().begin() as session:
        conversation, _ = fenced_turn(session, lease)
        context = ConversationContext.model_validate(conversation.context_state)
        context.pending_allergen_clarification = pending
        if pending is not None:
            previous = context.intent_execution
            if previous is not None and previous.status in {"WAITING_FOR_INPUT", "REPLAN_REQUIRED"}:
                context.intent_execution = abandon_plan(previous)
        else:
            context.pending_clarification = None
        if exclusions:
            context.constraints = merge_constraints(
                context.constraints,
                CartConstraints(allergens=list(exclusions)),
            )
        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1


def render_execution(result):
    execution = result["execution"]

    successful = [step for step in result["results"] if step.outcome.ok]

    cart_updates = [step for step in successful if step.tool in {"add_to_cart", "update_cart"}]

    if execution.status == "RECONCILIATION_REQUIRED":
        return AgentResult(
            kind="RECOVERY_REQUIRED",
            text="An operation requires verification. It will not be repeated automatically.",
        )

    if execution.status == "WAITING_FOR_INPUT":
        pending = execution.pending
        lines = [pending.question]

        for index, option in enumerate(pending.options, start=1):
            lines.append(f"{index}. {option.label}")

        if cart_updates:
            lines.insert(
                0,
                cart_summary(cart_updates[-1].outcome.data),
            )

        recommendation = pending.kind == "choice" and "?" not in pending.question

        payload = None

        if get_settings().genie_goal_compiler:
            payload = {
                "recommendation_ids": [
                    option.resource_id for option in pending.options if option.entity == "dish"
                ],
            }

        return AgentResult(
            kind="RECOMMENDATION" if recommendation else "CLARIFICATION",
            text="\n\n".join(lines),
            payload=payload,
        )

    notices = [receipt.notice for receipt in execution.receipts if receipt.notice]

    if execution.status == "FAILED":
        message = tool_error_summary(execution.failure_code)

        if execution.failure_code == "NO_ELIGIBLE_DISH":
            message = "I couldn't find an eligible dish within your requirements."

        elif execution.failure_code == "NO_ELIGIBLE_REPLACEMENT":
            message = (
                "I could not find an eligible replacement meeting your requirements. "
                "Your existing cart has not been changed."
            )

        elif execution.failure_code == "CART_EMPTY":
            message = "Your cart is empty. Which dish would you like to order?"

        elif execution.failure_code == "ITEM_NOT_IN_CART":
            message = "I couldn't identify that item in your cart."

        elif execution.failure_code in {
            "SELECTION_EXPIRED",
            "SELECTION_NO_LONGER_ELIGIBLE",
            "STALE_CART_VERSION",
        }:
            message = (
                "That selected dish or cart is no longer current. "
                "Please choose an eligible dish again."
            )

        elif execution.failure_code == "INVALID_QUANTITY":
            message = "That quantity change is not valid."

        elif execution.failure_code == "UNSUPPORTED_PLAN_ACTION":
            message = "This action is not enabled in the structured workflow yet."

        if cart_updates:
            message = cart_summary(cart_updates[-1].outcome.data) + "\n\n" + message

        if notices:
            message = "\n\n".join([*notices, message])

        return AgentResult(kind="TOOL_ERROR", text=message)

    if execution.status != "COMPLETED":
        return AgentResult(
            kind="EXECUTION_ERROR",
            text="The request could not be completed safely.",
        )

    if not successful:
        return AgentResult(
            kind="MESSAGE",
            text="How can I help you with your order?",
        )

    latest = successful[-1]

    if latest.tool == "get_menu" and len(execution.plan.steps) == 1:
        return render_named_menu(latest.outcome.data)

    if latest.tool == "preview_order":
        return AgentResult(
            kind="CHECKOUT_PREVIEW",
            text=preview_summary(latest.outcome.data),
            payload=latest.outcome.data,
        )

    response = finish_from_evidence(
        "",
        (latest.tool, latest.outcome),
    )

    if not notices:
        return response

    return AgentResult(
        kind=response.kind,
        text="\n\n".join([*notices, response.text]),
        payload=response.payload,
    )


def local_result(plan, profile):
    if len(plan.steps) != 1:
        return None

    action = plan.steps[0].action

    if action.kind == "conversation.clarify":
        question = action.question.strip()

        if question.count("?") > 1:
            question = "What would you like me to prioritize?"

        if not question.endswith("?"):
            question += "?"

        return AgentResult(kind="CLARIFICATION", text=question)

    if action.kind == "conversation.help":
        return AgentResult(
            kind="MESSAGE",
            text=(
                "I can find eligible food, show recommendations, "
                "manage your cart and preview checkout. "
                "Every order requires your confirmation."
            ),
        )

    if action.kind == "preferences.view":
        allergens = ", ".join(profile.allergens) or "None specified"

        return AgentResult(
            kind="MESSAGE",
            text=(
                f"Delivery city: {profile.city}\n"
                f"Diet: {profile.diet}\n"
                f"Allergens to avoid: {allergens}\n"
                f"Budget: {money(profile.budget * 100)}"
            ),
        )

    if action.kind == "conversation.out_of_scope":
        return AgentResult(
            kind="MESSAGE",
            text="I can help with food discovery, carts and food ordering.",
        )

    return None


async def run_structured_workflow(
    lease,
    executor,
    user_prompt,
    model_factory,
):
    request, context, cart, now, allergens = await asyncio.to_thread(read_snapshot, lease)

    prompt_data = json.loads(user_prompt)
    raw_profile = prompt_data["profile"]

    profile = ProfileConstraints(
        city=raw_profile["city"],
        diet=raw_profile["diet"],
        allergens=raw_profile["allergens_to_avoid"],
        budget=int(raw_profile["default_budget_inr"]),
    )

    async def persist(execution):
        await asyncio.to_thread(persist_progress, lease, execution)

    if get_settings().genie_goal_compiler and context.pending_cart_change is not None:
        immediate, preview_after = await asyncio.to_thread(
            resolve_chat_cart_change,
            lease,
        )

        if immediate is not None:
            if not preview_after:
                return immediate, None

            outcome = await executor.execute("preview_order", {})

            if outcome.outcome_unknown:
                return AgentResult(
                    kind="RECOVERY_REQUIRED",
                    text="The checkout preview requires verification.",
                ), None

            if outcome.ok:
                return AgentResult(
                    kind="CHECKOUT_PREVIEW",
                    text=preview_summary(outcome.data),
                    payload=outcome.data,
                ), None

            return immediate, None

        request, context, cart, now, allergens = await asyncio.to_thread(
            read_snapshot,
            lease,
        )

    if get_settings().genie_goal_compiler and context.pending_budget_quote is not None:
        resumed, message = await asyncio.to_thread(
            resolve_budget_quote,
            lease,
        )

        if message is not None:
            return AgentResult(kind="MESSAGE", text=message), None

        if resumed is not None:
            result = await run_plan(
                resumed,
                CommercePlanDriver(
                    executor,
                    recommendation_policy=True,
                ),
                persist,
            )

            return render_execution(result), None

        request, context, cart, now, allergens = await asyncio.to_thread(
            read_snapshot,
            lease,
        )

    resumed_allergy_request = False
    # Resolve a missing allergen before any commerce plan or model call. A reply
    # supplies a slot value, not a new authorization to execute unrelated actions.
    if get_settings().genie_goal_compiler and not (
        context.intent_execution is not None
        and context.intent_execution.status in {"RUNNING", "RECONCILIATION_REQUIRED"}
    ):
        message = prompt_data["current_request"]
        pending = context.pending_allergen_clarification
        known = set(profile.allergens) | set(
            context.constraints.allergens if context.constraints else []
        )
        if pending is not None:
            if normalized_answer(message) in CANCEL_REQUEST:
                await asyncio.to_thread(persist_allergen_clarification, lease, None)
                return AgentResult(
                    kind="MESSAGE", text="Request cancelled. No order was placed."
                ), None

            answer = parse_allergy_answer(message, set(allergens))
            if answer is None and (
                pending.expires_at <= now or pending.cart_version != cart.version
            ):
                await asyncio.to_thread(persist_allergen_clarification, lease, None)
                return AgentResult(
                    kind="CLARIFICATION",
                    text=(
                        "The earlier request expired or changed. "
                        "Please restate your food request and allergen restrictions."
                    ),
                ), None

            if answer is None:
                return AgentResult(
                    kind="CLARIFICATION",
                    text=QUESTION + " You can also say cancel request.",
                ), None

            known.update(answer)
            if not known and any(
                pending.original_request[match.end() :].lstrip().casefold().startswith(
                    (",", "and ", "or ", "/")
                )
                for match in REFERENCE.finditer(pending.original_request)
            ):
                await asyncio.to_thread(persist_allergen_clarification, lease, None)
                return AgentResult(
                    kind="CLARIFICATION",
                    text="Please restate the full food request and every ingredient to exclude.",
                ), None

            await asyncio.to_thread(
                persist_allergen_clarification, lease, None, sorted(known)
            )
            if pending.expires_at <= now or pending.cart_version != cart.version:
                return AgentResult(
                    kind="MESSAGE",
                    text=(
                        "I have recorded the exclusions for this conversation. "
                        "The earlier request is no longer current. Please restate your food request."
                    ),
                ), None

            message = replace_personal_reference(pending.original_request, sorted(known))
            resumed_allergy_request = True
            request, context, cart, now, allergens = await asyncio.to_thread(read_snapshot, lease)

        elif REFERENCE.search(message):
            if not known:
                pending = PendingAllergenClarification(
                    original_request=message,
                    source_turn_id=lease.turn_id,
                    cart_version=cart.version,
                    expires_at=now + timedelta(minutes=5),
                )
                await asyncio.to_thread(persist_allergen_clarification, lease, pending)
                return AgentResult(kind="CLARIFICATION", text=QUESTION), None

            message = replace_personal_reference(message, sorted(known))
            await asyncio.to_thread(
                persist_allergen_clarification, lease, None, sorted(known)
            )
            request, context, cart, now, allergens = await asyncio.to_thread(read_snapshot, lease)

        if message != prompt_data["current_request"]:
            if not message or len(message) > 4000:
                return AgentResult(
                    kind="CLARIFICATION", text="Please restate your food request more briefly."
                ), None
            prompt_data["current_request"] = message
            request = request.model_copy(update={"message": message})

    resolution = resolve_turn(
        request,
        context,
        cart=cart,
        now=now,
    )

    usage = None
    plan = resolution.plan
    execution = None
    authorization = None

    if resolution.route == "BLOCKED":
        if resolution.reason == "prior_execution_unresolved":
            return AgentResult(
                kind="RECOVERY_REQUIRED",
                text="The earlier operation needs to be verified.",
            ), usage

        return AgentResult(
            kind="CLARIFICATION",
            text="Those options are stale or unavailable. What would you like to find now?",
        ), usage

    if (
        get_settings().genie_goal_compiler
        and request.action == "MESSAGE"
        and requested_order_budget(request.message) is not None
    ):
        updated = await asyncio.to_thread(
            authorize_budget_for_turn,
            lease,
            cart.version,
        )

        return AgentResult(
            kind="MESSAGE",
            text=(
                f"Your budget for this order is now "
                f"{money(updated.budget_paise)}. "
                "Your saved default budget is unchanged. "
                "No order has been placed."
            ),
        ), None

    if resolution.route == "TRUSTED_CHECKOUT":
        return AgentResult(
            kind="CLARIFICATION",
            text="There is no current checkout preview to approve.",
        ), usage

    if get_settings().genie_goal_compiler and resolution.route == "SEMANTIC":
        menu_plan, immediate, pending_menu = await asyncio.to_thread(
            prepare_named_menu,
            lease,
            request.message or "",
            profile.city,
            cart.version,
            now,
            context.constraints,
        )

        if immediate is not None or menu_plan is not None:
            previous = context.intent_execution

            if previous is not None and previous.status in {
                "WAITING_FOR_INPUT",
                "REPLAN_REQUIRED",
            }:
                await persist(abandon_plan(previous))

        if immediate is not None:
            if pending_menu is not None:
                await persist(pending_menu)

            return immediate, usage

        if menu_plan is not None:
            plan = menu_plan
            resolution = IntentResolution(
                route="PLAN",
                reason="named_restaurant_menu",
                plan=plan,
            )

    if get_settings().genie_goal_compiler and resolution.route == "SEMANTIC":
        price_request = generic_price_discovery(
            request.message,
            profile.model_copy(update={"budget": cart.budget_paise // 100}),
            context.constraints,
            allergens,
        )
        if price_request is not None:
            if not price_request.ok:
                return AgentResult(kind="CLARIFICATION", text=price_request.question), usage

            previous = context.intent_execution
            if previous is not None and previous.status in {"WAITING_FOR_INPUT", "REPLAN_REQUIRED"}:
                await persist(abandon_plan(previous))

            authorization = price_request
            plan = authorization.plan
            resolution = IntentResolution(
                route="PLAN",
                reason="explicit_price_discovery",
                plan=plan,
            )

    if resolution.route == "RELATIVE_SWAP":
        execution, immediate = await asyncio.to_thread(
            prepare_relative_swap,
            lease,
            resolution.target_dish_id,
            cart.version,
        )

        if immediate is not None:
            previous = context.intent_execution

            if previous is not None and previous.status in {
                "WAITING_FOR_INPUT",
                "REPLAN_REQUIRED",
            }:
                await persist(abandon_plan(previous))

            return immediate, usage

    elif resolution.route == "SELECTED_ADD":
        execution = resolution.execution

    elif resolution.route == "PENDING_CHOICE":
        execution = resolve_choice(
            context.intent_execution,
            resolution.choice,
            cart_version=cart.version,
            now=now,
        )

        if execution.status == "REPLAN_REQUIRED":
            if (
                execution.plan.steps[0].id == "restaurant_choice"
                and execution.selected_option is not None
                and execution.selected_option.entity == "restaurant"
            ):
                execution = IntentExecution(
                    plan=build_menu_plan(
                        execution.selected_option.resource_id,
                        execution.plan.constraints,
                    ),
                )
            else:
                await persist(execution)

                return AgentResult(
                    kind="MESSAGE",
                    text=(
                        f"You selected {execution.selected_option.label}.\n"
                        "Tell me if you would like to add it to your cart."
                    ),
                ), usage

    elif resolution.route == "SEMANTIC":
        previous = context.intent_execution

        options = (
            previous.pending.options
            if previous is not None and previous.pending is not None
            else []
        )

        if previous is not None and previous.selected_option is not None:
            options = [previous.selected_option]

        if previous is not None and previous.status in {"WAITING_FOR_INPUT", "REPLAN_REQUIRED"}:
            # A new request supersedes older unresolved choices.
            await persist(abandon_plan(previous))

        use_goal_compiler = get_settings().genie_goal_compiler
        interpreter = interpret_intent if use_goal_compiler else interpret_request

        interpretation = await interpreter(
            SemanticRequest(
                message=prompt_data["current_request"],
                profile=profile,
                current_constraints=context.constraints,
                cart_items=[
                    {
                        "dish_id": item.dish_id,
                        "name": item.name,
                        "quantity": item.quantity,
                    }
                    for item in cart.items
                ][:100],
                offered_options=options,
                pending_question=context.pending_clarification,
                recent_conversation=prompt_data["recent_conversation"],
            ),
            model_factory=model_factory,
        )

        usage = interpretation.usage

        if not interpretation.ok:
            return AgentResult(
                kind="MODEL_ERROR",
                text="I couldn't interpret that request safely. Please try again.",
                payload={
                    "error_code": interpretation.error_code,
                },
            ), usage

        if use_goal_compiler:
            effective_profile = profile.model_copy(update={"budget": cart.budget_paise // 100})

            authorization = compile_customer_intent(
                request.message,
                interpretation.intent,
                effective_profile,
                context.constraints,
                allergens,
            )

            requested_budget = explicit_prompt_budget(request.message)

            current_budget = effective_profile.budget

            if context.constraints and context.constraints.budget is not None:
                current_budget = min(
                    current_budget,
                    context.constraints.budget,
                )

            if (
                not resumed_allergy_request
                and requested_budget is not None
                and requested_budget > current_budget
                and authorization.plan is not None
                and any(step.action.kind == "cart.add" for step in authorization.plan.steps)
            ):
                proposed_constraints = (context.constraints or CartConstraints()).model_copy(
                    update={"budget": requested_budget}
                )

                authorization = compile_customer_intent(
                    request.message,
                    interpretation.intent,
                    profile.model_copy(update={"budget": requested_budget}),
                    proposed_constraints,
                    allergens,
                )

                if authorization.plan is not None and any(
                    step.action.kind == "cart.add" for step in authorization.plan.steps
                ):
                    cart = await asyncio.to_thread(
                        authorize_budget_for_turn,
                        lease,
                        cart.version,
                        prompt_budget=requested_budget,
                    )
        else:
            authorization = authorize_semantic_plan(
                request.message,
                interpretation.plan,
                profile,
                context.constraints,
                allergens,
            )

        if not authorization.ok:
            return AgentResult(
                kind="CLARIFICATION",
                text=authorization.question,
            ), usage

        plan = authorization.plan

    if (
        resolution.route == "PLAN"
        and plan is not None
        and len(plan.steps) == 1
        and plan.steps[0].action.kind
        in {
            "orders.history",
            "orders.track",
            "orders.cancel",
        }
    ):
        original = plan

        plan, immediate = await asyncio.to_thread(
            prepare_order_request,
            lease,
            plan,
        )

        if immediate is not None:
            state = complete_step(
                start_step(
                    IntentExecution(plan=original),
                    original.steps[0].id,
                ),
                StepReceipt(step_id=original.steps[0].id),
            )

            await persist(state)

            return immediate, usage

    if get_settings().genie_goal_compiler and resolution.route == "PLAN" and plan is not None:
        immediate = await asyncio.to_thread(
            prepare_chat_cart_change,
            lease,
            plan,
            cart,
        )

        if immediate is not None:
            return immediate, usage

    if execution is None:
        execution = IntentExecution(
            plan=plan,
            required_cart_version=(
                cart.version
                if resolution.route == "PLAN"
                and plan.steps[0].action.kind
                in {
                    "cart.clear",
                    "cart.remove",
                    "cart.set_quantity",
                    "cart.adjust_quantity",
                }
                else None
            ),
            require_explicit_selection=(
                authorization is not None and not authorization.delegated_selection
            ),
        )

        immediate = local_result(plan, profile)

        if immediate is not None:
            execution = complete_step(
                start_step(execution, plan.steps[0].id),
                StepReceipt(step_id=plan.steps[0].id),
            )

            if immediate.kind == "CLARIFICATION":
                execution = offer_interaction(
                    execution,
                    PendingInteraction(
                        kind="clarification",
                        resume_plan=False,
                        question=immediate.text[:500],
                        cart_version=cart.version,
                        expires_at=now + timedelta(minutes=5),
                    ),
                )

            await persist(execution)

            return immediate, usage

    async def probe(execution):
        return await asyncio.to_thread(
            probe_budget_quote,
            lease,
            execution,
        )

    driver = CommercePlanDriver(
        executor,
        recommendation_policy=get_settings().genie_goal_compiler,
        allow_delegated_selection=(authorization is not None and authorization.delegated_selection),
        budget_quote_probe=(
            probe if get_settings().genie_goal_compiler and authorization is not None else None
        ),
    )

    result = await run_plan(
        execution,
        driver,
        persist,
    )

    if driver.budget_quote is not None:
        quote = await asyncio.to_thread(
            create_budget_quote,
            lease,
            result["execution"],
            driver.budget_quote,
        )

        if quote is not None:
            return AgentResult(
                kind="CLARIFICATION",
                text=(
                    f"Your current budget is {money(quote.original_budget_paise)}. "
                    f"I found {quote.quantity} portions of {quote.option.label} "
                    f"for {money(quote.total_paise)}. "
                    f"Would you like to authorize a budget of "
                    f"INR {quote.proposed_budget} for this order? "
                    "Reply yes to approve the budget, not to place the order."
                ),
                payload={
                    "recommendation_ids": [],
                },
            ), usage

    return render_execution(result), usage
