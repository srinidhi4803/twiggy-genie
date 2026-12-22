import asyncio
from datetime import UTC, datetime

import pytest

from backend.genie.executor import ToolOutcome
from backend.genie.intents import IntentPlan
from backend.genie.plan_actions import CommercePlanDriver
from backend.genie.plan_graph import run_plan
from backend.genie.plan_state import (
    ChoiceReply,
    IntentExecution,
    resolve_choice,
)


def line(identifier, name, quantity):
    return {
        "dish_id": identifier,
        "name": name,
        "restaurant_id": "R1",
        "quantity": quantity,
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": [],
        "unit_price_paise": 10000,
        "line_total_paise": quantity * 10000,
    }


def cart(*items, version=4):
    total = sum(item["line_total_paise"] for item in items)

    return {
        "cart_id": None,
        "version": version,
        "restaurant": None,
        "items": list(items),
        "total_paise": total,
        "total_rupees": total / 100,
        "eta_minutes": 20 if items else None,
        "budget_paise": 100000,
        "checkout_eligible": bool(items),
        "requires_additional_approval": False,
        "issues": [],
    }


class Executor:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def execute(self, name, arguments):
        self.calls.append((name, arguments))
        response = self.responses.pop(0)

        if isinstance(response, ToolOutcome):
            return response

        return ToolOutcome(ok=True, data=response)


def plan(kind, **fields):
    return IntentExecution(
        plan=IntentPlan.model_validate(
            {
                "constraints": {
                    "allergens": ["peanut"],
                    "budget": 600,
                },
                "steps": [
                    {
                        "id": "edit",
                        "action": {"kind": kind, **fields},
                    }
                ],
            }
        )
    )


def run(execution, executor):
    async def persist(state):
        pass

    return asyncio.run(
        run_plan(
            execution,
            CommercePlanDriver(executor),
            persist,
        )
    )["execution"]


@pytest.mark.parametrize(
    ("kind", "fields", "operation", "quantity"),
    [
        ("cart.set_quantity", {"quantity": 3}, "set_quantity", 3),
        ("cart.adjust_quantity", {"delta": 2}, "set_quantity", 4),
        ("cart.adjust_quantity", {"delta": -1}, "set_quantity", 1),
        ("cart.adjust_quantity", {"delta": -2}, "remove", None),
        ("cart.remove", {}, "remove", None),
    ],
)
def test_contextual_cart_operations(kind, fields, operation, quantity):
    initial = cart(line("D1", "Vegetable Bowl", 2))

    updated = (
        cart(line("D1", "Vegetable Bowl", quantity), version=5)
        if quantity is not None
        else cart(version=5)
    )

    executor = Executor(initial, updated)

    result = run(
        plan(kind, target={"source": "context"}, **fields),
        executor,
    )

    assert result.status == "COMPLETED"

    assert [name for name, _ in executor.calls] == [
        "view_cart",
        "update_cart",
    ]

    arguments = executor.calls[1][1]

    assert arguments["operation"] == operation
    assert arguments["dish_id"] == "D1"
    assert arguments["expected_version"] == 4
    assert arguments.get("quantity") == quantity
    assert arguments["constraints"]["allergens"] == ["peanut"]


def test_exact_named_cart_reference():
    executor = Executor(
        cart(
            line("D1", "Fruit Bowl", 1),
            line("D2", "Lemon Juice", 1),
        ),
        cart(line("D1", "Fruit Bowl", 1), version=5),
    )

    result = run(
        plan(
            "cart.remove",
            target={"source": "name", "value": "LEMON JUICE"},
        ),
        executor,
    )

    assert result.status == "COMPLETED"
    assert executor.calls[1][1]["dish_id"] == "D2"
    assert result.receipts[0].entities == []


def test_no_fuzzy_cart_mutation():
    executor = Executor(
        cart(line("D1", "Lemon Juice", 1)),
    )

    result = run(
        plan(
            "cart.remove",
            target={"source": "name", "value": "juice"},
        ),
        executor,
    )

    assert result.failure_code == "ITEM_NOT_IN_CART"
    assert len(executor.calls) == 1


def test_clear_cart():
    executor = Executor(
        cart(line("D1", "Soup", 1)),
        cart(version=5),
    )

    result = run(plan("cart.clear"), executor)

    assert result.status == "COMPLETED"
    assert executor.calls[1][1]["operation"] == "clear"
    assert result.receipts[0].entities == []


def test_ambiguous_quantity_requires_selection():
    original = cart(
        line("D1", "Rice Bowl", 1),
        line("D2", "Fresh Juice", 1),
    )

    executor = Executor(original)

    waiting = run(
        plan(
            "cart.set_quantity",
            target={"source": "context"},
            quantity=2,
        ),
        executor,
    )

    assert waiting.status == "WAITING_FOR_INPUT"
    assert len(waiting.pending.options) == 2
    assert len(executor.calls) == 1

    resumed = resolve_choice(
        waiting,
        ChoiceReply(
            interaction_id=waiting.pending.id,
            ordinal=2,
        ),
        cart_version=4,
        now=datetime.now(UTC),
    )

    continuation = Executor(
        original,
        cart(
            line("D1", "Rice Bowl", 1),
            line("D2", "Fresh Juice", 2),
            version=5,
        ),
    )

    result = run(resumed, continuation)

    assert result.status == "COMPLETED"
    assert continuation.calls[1][1]["dish_id"] == "D2"
    assert [entity.resource_id for entity in result.receipts[0].entities] == ["D2"]


def test_negative_resulting_quantity_rejected():
    executor = Executor(
        cart(line("D1", "Salad", 1)),
    )

    result = run(
        plan(
            "cart.adjust_quantity",
            target={"source": "context"},
            delta=-3,
        ),
        executor,
    )

    assert result.failure_code == "INVALID_QUANTITY"
    assert len(executor.calls) == 1


def test_empty_cart_edit_is_safe():
    executor = Executor(cart())

    result = run(
        plan(
            "cart.set_quantity",
            target={"source": "context"},
            quantity=2,
        ),
        executor,
    )

    assert result.failure_code == "CART_EMPTY"
    assert len(executor.calls) == 1


def test_unknown_mutation_is_not_retried():
    executor = Executor(
        cart(line("D1", "Soup", 1)),
        ToolOutcome(
            ok=False,
            error_code="MCP_TRANSPORT_FAILURE",
            outcome_unknown=True,
        ),
    )

    execution = plan(
        "cart.remove",
        target={"source": "context"},
    )

    result = run(execution, executor)

    assert result.status == "RECONCILIATION_REQUIRED"

    run(result, executor)
    assert len(executor.calls) == 2


def test_unverified_replacement_rejected_before_execution():
    executor = Executor()

    result = run(
        plan(
            "cart.replace",
            target={"source": "context"},
            replacement={"source": "name", "value": "Salad"},
        ),
        executor,
    )

    assert result.failure_code == "REPLACEMENT_DISCOVERY_REQUIRED"
    assert executor.calls == []
