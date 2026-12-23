from uuid import UUID

from sqlalchemy import select

from backend.db import get_session_factory
from backend.genie.agent_loop import AgentResult
from backend.genie.consent import normalized_message
from backend.genie.intent_resolver import normalize_message
from backend.genie.intents import IntentPlan
from backend.genie.responses import money
from backend.genie.schemas import ConversationContext
from backend.genie.state import fenced_turn, renew_lease
from backend.models import Order

ACTIVE_STATUSES = {
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
}

CANCELLATION_COMMANDS = {
    "cancel my order",
    "please cancel my order",
    "cancel the order",
    "cancel my last order",
}


def public_order(order):
    return {
        "order_id": str(order.id),
        "restaurant_name": order.restaurant_name,
        "status": order.status,
        "total_paise": order.total_paise,
        "eta_minutes": order.eta_minutes,
        "created_at": order.created_at.isoformat(),
    }


def order_line(order):
    return (
        f"- {order.restaurant_name}: {order.status}, "
        f"{money(order.total_paise)} "
        f"(Order ID: {order.id})"
    )


def prepare_order_request(lease, plan):
    action = plan.steps[0].action

    with get_session_factory().begin() as session:
        conversation, turn = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        message = normalize_message(turn.user_message or "")

        statement = (
            select(Order)
            .where(Order.user_id == lease.user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        )

        if action.kind == "orders.history":
            orders = session.scalars(statement.limit(10)).all()

            text = (
                "Your recent orders:\n" + "\n".join(order_line(order) for order in orders)
                if orders
                else "You have not placed any orders yet."
            )

            return None, AgentResult(
                kind="MESSAGE",
                text=text,
                payload={
                    "orders": [public_order(order) for order in orders],
                },
            )

        if action.kind not in {"orders.track", "orders.cancel"}:
            raise ValueError("Expected an order management action")

        reference = action.target

        if action.kind == "orders.cancel":
            actual = normalized_message(turn.user_message)

            authorized = (
                actual
                in {
                    f"cancel order {reference.value}",
                    f"please cancel order {reference.value}",
                }
                if reference.source == "id"
                else actual in CANCELLATION_COMMANDS
            )

            if not authorized:
                return None, AgentResult(
                    kind="CLARIFICATION",
                    text="Please explicitly specify which order to cancel.",
                )

        if reference.source == "id":
            try:
                order_id = UUID(reference.value)
            except (TypeError, ValueError, AttributeError):
                return None, AgentResult(
                    kind="CLARIFICATION",
                    text="Please provide a valid order ID.",
                )

            orders = session.scalars(statement.where(Order.id == order_id).limit(1)).all()

        elif reference.source == "context":
            if message in {
                "track my last order",
                "cancel my last order",
            }:
                orders = session.scalars(statement.limit(1)).all()

            else:
                orders = session.scalars(
                    statement.where(Order.status.in_(ACTIVE_STATUSES)).limit(10)
                ).all()

        else:
            return None, AgentResult(
                kind="CLARIFICATION",
                text="Which order do you mean?",
            )

        if not orders:
            text = (
                "I couldn't find that order in your account."
                if reference.source == "id"
                else "I couldn't find a matching order in your account."
            )

            return None, AgentResult(
                kind="TOOL_ERROR",
                text=text,
                payload={"error_code": "ORDER_NOT_FOUND"},
            )

        if len(orders) > 1:
            operation = "cancel" if action.kind == "orders.cancel" else "track"

            lines = [
                "You have multiple active orders. Which one do you mean?",
                *[order_line(order) for order in orders],
                f"Use '{operation} order' followed by the order ID.",
            ]

            return None, AgentResult(
                kind="CLARIFICATION",
                text="\n".join(lines),
            )

        selected = orders[0]

        # Bind the exact owned order before the existing independent
        # MCP cancellation authorization check.
        context.last_order_id = selected.id

        conversation.context_state = context.model_dump(mode="json")
        conversation.context_version += 1

        renew_lease(session, lease)

        payload = plan.model_dump()

        payload["steps"][0]["action"]["target"] = {
            "entity": "order",
            "source": "id",
            "value": str(selected.id),
        }

        return IntentPlan.model_validate(payload), None
