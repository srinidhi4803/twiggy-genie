import asyncio
from datetime import UTC, datetime

import pytest

from backend.genie.executor import ToolOutcome
from backend.genie.intents import IntentPlan
from backend.genie.plan_actions import (
    CommercePlanDriver,
    compile_discovery,
)
from backend.genie.plan_graph import run_plan
from backend.genie.plan_state import (
    ChoiceReply,
    IntentExecution,
    resolve_choice,
    selected_add_execution,
)


def proposal(*, guided=False, named=False, add=False):
    discovery = {
        "kind": "discovery.guided" if guided else "discovery.search",
        "selection_hint": "choose_best",
    }

    if named:
        discovery["restaurant"] = {
            "source": "name",
            "value": "Requested Kitchen",
        }

    steps = [{"id": "find", "action": discovery}]

    if add:
        steps.append(
            {
                "id": "add",
                "depends_on": ["find"],
                "action": {
                    "kind": "cart.add",
                    "target": {
                        "source": "step_result",
                        "from_step": "find",
                    },
                    "quantity": 2,
                },
            }
        )

    return IntentPlan.model_validate(
        {
            "constraints": {
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 500,
                "max_eta_minutes": 30,
            },
            "steps": steps,
        }
    )


def search_result(status=None, count=3):
    restaurants = []

    for index in range(count):
        restaurant_id = f"R{index}"
        restaurant = {
            "id": restaurant_id,
            "name": f"Eligible Kitchen {index}",
            "city": "Test City",
            "cuisine": "Indian",
            "rating": 4.7,
            "open_hours": "10:00-22:00",
            "is_open": True,
            "price_band": 2,
        }

        dish = {
            "id": f"D{index}",
            "restaurant_id": restaurant_id,
            "name": f"Eligible Dish {index}",
            "veg_type": "veg",
            "jain_friendly": True,
            "spice_level": 2,
            "allergens": [],
            "price_paise": 15000,
            "price_rupees": 150,
            "quantity": 2,
            "line_total_paise": 30000,
            "prep_minutes": 12,
            "eta_minutes": 20,
            "rating": 4.5,
        }

        restaurants.append(
            {
                "restaurant": restaurant,
                "distance_km": 0.5 + index,
                "matching_dishes": [dish],
                "matched_dish_count": 1,
            }
        )

    return {
        "requested_restaurant_status": status,
        "restaurants": restaurants,
        "matching_restaurant_count": count,
        "matching_dish_count": count,
        "budget_paise": 50000,
    }


def menu_result(*, available=True):
    entry = search_result(count=1)["restaurants"][0]

    return {
        "restaurant": entry["restaurant"],
        "dishes": entry["matching_dishes"] if available else [],
        "matching_dish_count": 1 if available else 0,
        "budget_paise": 50000,
    }


def cart_result(version=0, dish_id=None):
    items = []

    if dish_id is not None:
        items.append(
            {
                "dish_id": dish_id,
                "name": "Eligible dish",
                "restaurant_id": "R0",
                "quantity": 2,
                "veg_type": "veg",
                "jain_friendly": True,
                "allergens": [],
                "unit_price_paise": 15000,
                "line_total_paise": 30000,
            }
        )

    return {
        "cart_id": None,
        "version": version,
        "restaurant": None,
        "items": items,
        "total_paise": 30000 if items else 0,
        "total_rupees": 300 if items else 0,
        "eta_minutes": 20 if items else None,
        "budget_paise": 50000,
        "checkout_eligible": bool(items),
        "requires_additional_approval": False,
        "issues": [],
    }


class SequenceExecutor:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def execute(self, name, arguments):
        self.calls.append((name, arguments))
        response = self.responses.pop(0)

        if isinstance(response, ToolOutcome):
            return response

        return ToolOutcome(ok=True, data=response)


def execute(execution, executor):
    async def persist(state):
        pass

    return asyncio.run(
        run_plan(
            execution,
            CommercePlanDriver(
                executor,
                allow_delegated_selection=True,
            ),
            persist,
        )
    )


def test_guided_search_defaults_to_nearest():
    filters = compile_discovery(IntentExecution(plan=proposal(guided=True)))

    assert filters.sort == "nearest"
    assert filters.limit == 3
    assert filters.dishes_per_restaurant == 1


def test_guided_discovery_defers_selection():
    executor = SequenceExecutor(
        search_result(),
        cart_result(),
    )

    result = execute(
        IntentExecution(plan=proposal(guided=True)),
        executor,
    )

    state = result["execution"]

    assert state.status == "WAITING_FOR_INPUT"
    assert state.cursor == 1
    assert len(state.pending.options) == 3
    assert "km" in state.pending.options[0].label

    assert [name for name, _ in executor.calls] == [
        "search_restaurants",
        "view_cart",
    ]

    chosen = resolve_choice(
        state,
        ChoiceReply(
            interaction_id=state.pending.id,
            ordinal=2,
        ),
        cart_version=0,
        now=datetime.now(UTC),
    )

    assert chosen.status == "REPLAN_REQUIRED"
    assert chosen.selected_option.resource_id == "D1"


@pytest.mark.parametrize(
    "status",
    ["not_found", "closed", "no_eligible_dishes"],
)
def test_alternatives_preserve_constraints_and_require_choice(status):
    executor = SequenceExecutor(
        search_result(status, count=0),
        search_result(count=1),
        cart_result(),
    )

    result = execute(
        IntentExecution(plan=proposal(named=True, add=True)),
        executor,
    )

    state = result["execution"]

    assert state.status == "WAITING_FOR_INPUT"
    assert state.pending.resume_plan
    assert state.receipts[0].notice
    assert len(state.pending.options) == 1

    assert [name for name, _ in executor.calls] == [
        "search_restaurants",
        "search_restaurants",
        "view_cart",
    ]

    original = executor.calls[0][1]
    alternative = executor.calls[1][1]

    assert original["restaurant_name"] == "Requested Kitchen"
    assert "restaurant_name" not in alternative

    for field in (
        "diet",
        "allergens",
        "budget",
        "quantity",
        "max_eta_minutes",
    ):
        assert alternative[field] == original[field]

    assert alternative["quantity"] == 2


def test_selected_alternative_resumes_without_repeating_search():
    executor = SequenceExecutor(
        search_result("not_found", count=0),
        search_result(count=1),
        cart_result(version=4),
    )

    waiting = execute(
        IntentExecution(plan=proposal(named=True, add=True)),
        executor,
    )["execution"]

    resumed = resolve_choice(
        waiting,
        ChoiceReply(
            interaction_id=waiting.pending.id,
            ordinal=1,
        ),
        cart_version=4,
        now=datetime.now(UTC),
    )

    continuation = SequenceExecutor(
        cart_result(version=4),
        menu_result(),
        cart_result(version=5, dish_id="D0"),
    )

    complete = execute(resumed, continuation)["execution"]

    assert complete.status == "COMPLETED"

    assert [name for name, _ in continuation.calls] == [
        "view_cart",
        "get_menu",
        "add_to_cart",
    ]

    arguments = continuation.calls[2][1]

    assert arguments["dish_id"] == "D0"
    assert arguments["quantity"] == 2
    assert arguments["expected_version"] == 4


def test_no_eligible_alternatives_does_not_mutate():
    executor = SequenceExecutor(
        search_result("not_found", count=0),
        search_result(count=0),
    )

    state = execute(
        IntentExecution(plan=proposal(named=True, add=True)),
        executor,
    )["execution"]

    assert state.status == "FAILED"
    assert state.failure_code == "NO_ELIGIBLE_DISH"
    assert "No eligible alternatives" in state.receipts[0].notice

    assert [name for name, _ in executor.calls] == [
        "search_restaurants",
        "search_restaurants",
    ]


def test_available_restaurant_does_not_trigger_fallback():
    executor = SequenceExecutor(
        search_result("available", count=1),
    )

    state = execute(
        IntentExecution(plan=proposal(named=True)),
        executor,
    )["execution"]

    assert state.status == "COMPLETED"
    assert state.receipts[0].notice is None
    assert len(executor.calls) == 1


def test_alternative_search_failure_is_not_reported_as_success():
    executor = SequenceExecutor(
        search_result("closed", count=0),
        ToolOutcome(ok=False, error_code="MCP_TRANSPORT_FAILURE"),
    )

    state = execute(
        IntentExecution(plan=proposal(named=True, add=True)),
        executor,
    )["execution"]

    assert state.status == "FAILED"
    assert "could not retrieve alternatives" in state.receipts[0].notice
    assert len(executor.calls) == 2


@pytest.mark.parametrize("available", [True, False])
def test_guided_selection_can_be_added_later(available):
    waiting = execute(
        IntentExecution(plan=proposal(guided=True)),
        SequenceExecutor(
            search_result(count=1),
            cart_result(version=4),
        ),
    )["execution"]

    selected = resolve_choice(
        waiting,
        ChoiceReply(
            interaction_id=waiting.pending.id,
            ordinal=1,
        ),
        cart_version=4,
        now=datetime.now(UTC),
    )

    resumed = selected_add_execution(
        selected,
        quantity=2,
        cart_version=4,
        now=datetime.now(UTC),
    )

    responses = [
        cart_result(version=4),
        menu_result(available=available),
    ]

    if available:
        responses.append(cart_result(version=5, dish_id="D0"))

    executor = SequenceExecutor(*responses)

    result = execute(resumed, executor)["execution"]

    assert executor.calls[0][0] == "view_cart"
    assert executor.calls[1][0] == "get_menu"

    menu_args = executor.calls[1][1]

    assert menu_args["restaurant_id"] == "R0"
    assert menu_args["filters"]["quantity"] == 2
    assert menu_args["filters"]["allergens"] == ["peanut"]
    assert menu_args["filters"]["max_eta_minutes"] == 30

    if available:
        assert result.status == "COMPLETED"
        assert executor.calls[2][0] == "add_to_cart"
        assert executor.calls[2][1]["dish_id"] == "D0"
        assert executor.calls[2][1]["quantity"] == 2
        assert result.selected_option is None

    else:
        assert result.status == "FAILED"
        assert result.failure_code == "SELECTION_NO_LONGER_ELIGIBLE"
        assert len(executor.calls) == 2
