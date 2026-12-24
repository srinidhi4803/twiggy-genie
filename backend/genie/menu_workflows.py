import re
from datetime import timedelta

from sqlalchemy import select

from backend.catalogue.schemas import MenuResult
from backend.db import get_session_factory
from backend.genie.agent_loop import AgentResult
from backend.genie.intents import IntentPlan
from backend.genie.plan_state import (
    EntityOption,
    IntentExecution,
    PendingInteraction,
    StepReceipt,
    complete_step,
    offer_interaction,
    start_step,
)
from backend.genie.state import fenced_turn
from backend.models.catalogue import Restaurant

MENU_PATTERN = re.compile(
    r"^(?:please\s+)?(?:"
    r"what(?:'s| is| are)\s+available\s+(?:in|at|from)|"
    r"what\s+dishes\s+are\s+available\s+(?:in|at|from)|"
    r"(?:show|get|display|list|view)(?:\s+me)?\s+"
    r"(?:the\s+)?menu\s+(?:of|at|from|for|in)|"
    r"menu\s+(?:of|at|from|for|in)"
    r")\s+(.+)$"
)

SEARCH_PATTERN = re.compile(
    r"^(?:please\s+)?(?:search(?:\s+for)?|find|"
    r"look\s+up|look\s+for|show(?:\s+me)?)\s+(.+)$"
)


def name_tokens(value):
    return re.findall(r"\w+", value.casefold())


def restaurant_reference(message):
    value = message.casefold().strip().rstrip(".?!")

    match = MENU_PATTERN.fullmatch(value)
    if match:
        return match.group(1), True, True

    match = SEARCH_PATTERN.fullmatch(value)
    if match:
        name = match.group(1)
        explicit = name.startswith("restaurant ")

        if explicit:
            name = name.removeprefix("restaurant ").strip()

        return name, explicit, explicit or len(name_tokens(name)) >= 2

    if value.endswith(" menu"):
        return value.removesuffix(" menu"), True, True

    # Bare names are eligible for exact matching only.
    if re.fullmatch(r"[\w\s&'().-]+", value):
        return value, False, False

    return None


def match_restaurants(restaurants, reference, allow_partial=True):
    requested = name_tokens(reference)

    if not requested:
        return []

    exact = [row for row in restaurants if name_tokens(row.name) == requested]

    if exact or not allow_partial:
        return exact

    return [
        row
        for row in restaurants
        if any(
            name_tokens(row.name)[i : i + len(requested)] == requested
            for i in range(len(name_tokens(row.name)))
        )
    ]


def build_menu_plan(restaurant_id, constraints=None):
    return IntentPlan.model_validate(
        {
            "constraints": (
                constraints.model_dump(exclude_none=True) if constraints is not None else {}
            ),
            "steps": [
                {
                    "id": "restaurant_menu",
                    "action": {
                        "kind": "discovery.menu",
                        "restaurant": {
                            "entity": "restaurant",
                            "source": "id",
                            "value": restaurant_id,
                        },
                    },
                }
            ],
        }
    )


def prepare_named_menu(lease, message, city, cart_version, now, constraints=None):
    parsed = restaurant_reference(message)

    if parsed is None:
        return None, None, None

    reference, explicit, allow_partial = parsed

    with get_session_factory().begin() as session:
        fenced_turn(session, lease)

        restaurants = session.execute(
            select(
                Restaurant.id,
                Restaurant.name,
                Restaurant.city,
                Restaurant.is_open,
            ).order_by(Restaurant.name, Restaurant.id)
        ).all()

    matches = match_restaurants(restaurants, reference, allow_partial)

    if not matches:
        if explicit:
            return (
                None,
                AgentResult(
                    kind="MESSAGE",
                    text=f"I couldn't find that restaurant in {city}.",
                ),
                None,
            )

        # Ordinary dish and cuisine searches continue normally.
        return None, None, None

    local = [row for row in matches if row.city.casefold() == city.casefold()]

    if not local:
        return (
            None,
            AgentResult(
                kind="MESSAGE",
                text=f"That restaurant is not available in {city}.",
            ),
            None,
        )

    if len(local) == 1:
        if not local[0].is_open:
            return (
                None,
                AgentResult(
                    kind="MESSAGE",
                    text=f"{local[0].name} is currently closed.",
                ),
                None,
            )

        return build_menu_plan(local[0].id, constraints), None, None

    if len(local) > 10:
        return (
            None,
            AgentResult(
                kind="CLARIFICATION",
                text=(
                    f"I found {len(local)} matching branches. "
                    "Could you specify the restaurant's full name?"
                ),
            ),
            None,
        )

    question = "Which restaurant would you like to view?"

    options = [
        EntityOption(
            entity="restaurant",
            resource_id=row.id,
            label=(row.name if row.is_open else f"{row.name} (Closed)"),
        )
        for row in local
    ]

    plan = IntentPlan.model_validate(
        {
            "constraints": (
                constraints.model_dump(exclude_none=True) if constraints is not None else {}
            ),
            "steps": [
                {
                    "id": "restaurant_choice",
                    "action": {
                        "kind": "conversation.clarify",
                        "reason": "restaurant",
                        "question": question,
                    },
                }
            ],
        }
    )

    execution = complete_step(
        start_step(
            IntentExecution(plan=plan),
            "restaurant_choice",
        ),
        StepReceipt(step_id="restaurant_choice"),
    )

    execution = offer_interaction(
        execution,
        PendingInteraction(
            kind="choice",
            resume_plan=False,
            question=question,
            options=options,
            cart_version=cart_version,
            expires_at=now + timedelta(minutes=5),
        ),
    )

    lines = [question]

    for index, option in enumerate(options, start=1):
        lines.append(f"{index}. {option.label}")

    return (
        None,
        AgentResult(
            kind="CLARIFICATION",
            text="\n\n".join(lines),
        ),
        execution,
    )


def render_named_menu(data):
    menu = MenuResult.model_validate(data)
    name = menu.restaurant.name

    if not menu.restaurant.is_open:
        return AgentResult(
            kind="MESSAGE",
            text=f"{name} is currently closed.",
        )

    if not menu.dishes:
        return AgentResult(
            kind="MESSAGE",
            text=(f"{name} has no available dishes matching your current requirements."),
        )

    lines = [f"Available dishes at {name}:"]

    for dish in menu.dishes:
        lines.append(
            f"- {dish.name}: INR {dish.price_rupees:.2f}"
            f" | {dish.eta_minutes} min"
            f" | {dish.rating:.1f}/5"
        )

    if menu.matching_dish_count > len(menu.dishes):
        lines.append(f"Showing {len(menu.dishes)} of {menu.matching_dish_count} eligible dishes.")

    return AgentResult(
        kind="RECOMMENDATION",
        text="\n".join(lines),
        payload=data,
    )
