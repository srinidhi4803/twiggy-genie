from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.cart.budget_approval import CartChange
from backend.cart.schemas import CartConstraints
from backend.cart.service import lock_cart, lock_profile
from backend.models.genie import GenieEvent, GenieTurn
from backend.policies.constraints import PolicyViolation


class RecommendationCartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_id: UUID
    search_call_id: UUID
    dish_id: str = Field(min_length=1, max_length=16)
    expected_version: int = Field(ge=0)


def resolve_recommendation(
    session: Session,
    user_id: UUID,
    request: RecommendationCartRequest,
) -> CartChange:
    turn = session.scalar(
        select(GenieTurn).where(
            GenieTurn.id == request.turn_id,
            GenieTurn.user_id == user_id,
            GenieTurn.status == "COMPLETED",
        )
    )

    if turn is None:
        raise PolicyViolation(
            "INVALID_RECOMMENDATION",
            "This recommendation is unavailable.",
        )

    events = session.scalars(
        select(GenieEvent).where(GenieEvent.turn_id == turn.id).order_by(GenieEvent.sequence)
    ).all()

    completed = next(
        (
            event
            for event in reversed(events)
            if event.event_type == "tool_completed"
            and event.payload.get("name") == "search_restaurants"
        ),
        None,
    )

    call_id = str(request.search_call_id)

    if completed is None or completed.payload.get("call_id") != call_id:
        raise PolicyViolation(
            "INVALID_RECOMMENDATION",
            "The selected search result is unavailable.",
        )

    started = next(
        (
            event
            for event in events
            if event.event_type == "tool_started"
            and event.payload.get("call_id") == call_id
            and event.payload.get("name") == "search_restaurants"
        ),
        None,
    )

    result = completed.payload.get("result", {})

    eligible_ids = [
        dish["id"]
        for match in result.get("restaurants", [])
        for dish in match.get("matching_dishes", [])
    ]

    assistant = next(
        (event for event in reversed(events) if event.event_type == "assistant_message"),
        None,
    )

    displayed_ids = assistant.payload.get("recommendation_ids") if assistant is not None else None

    if isinstance(displayed_ids, list):
        eligible_ids = [dish_id for dish_id in eligible_ids if dish_id in displayed_ids]
    else:
        eligible_ids = eligible_ids[:3]

    if started is None or request.dish_id not in eligible_ids:
        raise PolicyViolation(
            "INVALID_RECOMMENDATION",
            "Please select an available recommendation.",
        )

    arguments = started.payload.get("arguments", {})

    profile = lock_profile(session, user_id)
    cart, _ = lock_cart(session, user_id)

    budget = arguments.get("budget")

    # An explicit cart budget approval supersedes the older
    # recommendation's monetary limit for subsequent additions.
    if (
        cart is not None
        and cart.approved_budget_paise is not None
        and cart.approved_budget_profile_version == profile.version
    ):
        budget = None

    constraints = CartConstraints(
        diet=arguments.get("diet"),
        allergens=arguments.get("allergens") or [],
        budget=budget,
        max_eta_minutes=arguments.get("max_eta_minutes"),
    )

    return CartChange(
        operation="add",
        dish_id=request.dish_id,
        quantity=1,
        expected_version=request.expected_version,
        constraints=constraints,
    )
