"""Load authenticated delivered-order history; rank only eligible catalogue rows."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.catalogue.preferences import (
    HISTORY_LIMIT,
    HistoryItem,
    PreferenceHistory,
    rank_items,
)
from backend.catalogue.schemas import PersonalizationSummary, PersonalizedDish
from backend.models import Dish, Order, OrderItem, Restaurant


def load_history(session: Session, user_id: UUID) -> PreferenceHistory:
    # Bound by orders, not joined rows. Status and ownership are checked in both queries.
    order_ids = list(
        session.scalars(
            select(Order.id)
            .where(Order.user_id == user_id, Order.status == "DELIVERED")
            .order_by(Order.created_at.desc(), Order.id)
            .limit(HISTORY_LIMIT)
        )
    )
    if not order_ids:
        return PreferenceHistory()

    statement = (
        select(
            Order.id,
            OrderItem.dish_id,
            OrderItem.dish_name,
            Order.restaurant_id,
            Restaurant.cuisine,
            Dish.spice_level,
        )
        .select_from(Order)
        .join(OrderItem, OrderItem.order_id == Order.id)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .join(Dish, Dish.id == OrderItem.dish_id)
        .where(
            Order.id.in_(order_ids),
            Order.user_id == user_id,
            Order.status == "DELIVERED",
        )
    )
    by_order = {key: [] for key in order_ids}
    for order_id, dish_id, name, restaurant_id, cuisine, spice in session.execute(statement):
        by_order[order_id].append(HistoryItem(dish_id, name, restaurant_id, cuisine, spice))
    return PreferenceHistory.from_orders(list(by_order.values()))


def personalize_candidates(session, user_id, candidates, sort):
    """No history access for ordinary searches; no new candidates or mutations."""
    if sort != "personalized":
        return candidates, None

    history = load_history(session, user_id)
    ranked = rank_items(
        history,
        (
            HistoryItem(
                candidate.dish.id,
                candidate.dish.name,
                candidate.restaurant.id,
                candidate.restaurant.cuisine,
                candidate.dish.spice_level,
            )
            for candidate in candidates
        ),
    )
    by_id = {candidate.dish.id: candidate for candidate in candidates}
    ordered = [by_id[key] for key, _, _ in ranked]
    if not ordered:
        status = "no_eligible_matches"
    elif not history.order_count:
        status = "no_history"
    elif not any(score for _, score, _ in ranked):
        status = "no_matching_history"
    else:
        status = "history_ranked"

    return ordered, PersonalizationSummary(
        status=status,
        history_order_count=history.order_count,
        ranked_dishes=[
            PersonalizedDish(dish_id=key, rank=index, reasons=list(reasons))
            for index, (key, _, reasons) in enumerate(ranked, 1)
        ],
    )


def visible_summary(summary, dish_ids):
    """Return explanations only for actual returned candidates, not the whole pool."""
    if summary is None:
        return None
    visible = set(dish_ids)
    return summary.model_copy(
        update={
            "ranked_dishes": [item for item in summary.ranked_dishes if item.dish_id in visible]
        }
    )
