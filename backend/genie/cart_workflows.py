from backend.cart.service import view_cart
from backend.db import get_session_factory
from backend.genie.agent_loop import AgentResult
from backend.genie.intents import IntentPlan
from backend.genie.plan_state import IntentExecution
from backend.genie.schemas import ConversationContext
from backend.genie.state import fenced_turn, renew_lease
from backend.models import Dish


def build_milder_replacement(cart, target, spice_level, context):
    if spice_level <= 0:
        return None, AgentResult(
            kind="MESSAGE",
            text=(
                "That dish is already at the lowest recorded spice level. "
                "Would you like a different dish instead?"
            ),
        )

    constraints = (
        context.constraints.model_dump(exclude_none=True) if context.constraints is not None else {}
    )

    budget_paise = cart.budget_paise

    if constraints.get("budget") is not None:
        budget_paise = min(
            budget_paise,
            constraints["budget"] * 100,
        )

    other_items_total = cart.total_paise - target.line_total_paise

    available_paise = budget_paise - other_items_total

    max_price = available_paise // target.quantity // 100

    if max_price < 1:
        return None, AgentResult(
            kind="TOOL_ERROR",
            text="There is no remaining budget for an eligible replacement.",
        )

    plan = IntentPlan.model_validate(
        {
            "constraints": constraints,
            "steps": [
                {
                    "id": "find_milder",
                    "action": {
                        "kind": "discovery.menu",
                        "restaurant": {
                            "source": "id",
                            "value": target.restaurant_id,
                        },
                        "constraints": {
                            "spice_max": spice_level - 1,
                            "max_price": max_price,
                            "ranking": "rating",
                        },
                    },
                },
                {
                    "id": "replace_selected",
                    "depends_on": ["find_milder"],
                    "action": {
                        "kind": "cart.replace",
                        "target": {
                            "source": "id",
                            "value": target.dish_id,
                        },
                        "replacement": {
                            "source": "step_result",
                            "from_step": "find_milder",
                        },
                        "quantity": target.quantity,
                    },
                },
            ],
        }
    )

    return IntentExecution(
        plan=plan,
        required_cart_version=cart.version,
        require_explicit_selection=True,
    ), None


def prepare_relative_swap(lease, target_dish_id, expected_version):
    with get_session_factory().begin() as session:
        conversation, _ = fenced_turn(session, lease)

        context = ConversationContext.model_validate(conversation.context_state)

        cart = view_cart(session, lease.user_id)

        if cart.version != expected_version:
            return None, AgentResult(
                kind="CLARIFICATION",
                text="Your cart has changed. Which dish should I replace now?",
            )

        target = next(
            (item for item in cart.items if item.dish_id == target_dish_id),
            None,
        )

        if target is None:
            return None, AgentResult(
                kind="CLARIFICATION",
                text="I could not find that dish in your current cart.",
            )

        dish = session.get(Dish, target.dish_id)

        if dish is None or dish.restaurant_id != target.restaurant_id:
            return None, AgentResult(
                kind="TOOL_ERROR",
                text="The selected dish is no longer available.",
            )

        renew_lease(session, lease)

        return build_milder_replacement(
            cart,
            target,
            dish.spice_level,
            context,
        )
