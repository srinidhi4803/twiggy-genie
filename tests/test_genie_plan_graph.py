import asyncio

import pytest

from backend.genie.executor import ToolOutcome
from backend.genie.intents import IntentPlan
from backend.genie.plan_actions import (
    CommercePlanDriver,
    PreparedCall,
    compile_discovery,
)
from backend.genie.plan_graph import run_plan
from backend.genie.plan_state import (
    IntentExecution,
    fail_step,
    start_step,
)


def plan():
    return IntentPlan.model_validate(
        {
            "constraints": {
                "diet": "veg",
                "allergens": ["peanut"],
                "budget": 600,
            },
            "steps": [
                {
                    "id": "find",
                    "action": {
                        "kind": "discovery.search",
                        "query": "dosa",
                        "quantity": 1,
                    },
                },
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
                        "constraints": {
                            "allergens": ["dairy"],
                            "budget": 500,
                        },
                    },
                },
                {
                    "id": "review",
                    "depends_on": ["add"],
                    "action": {
                        "kind": "checkout.preview",
                    },
                },
            ],
        }
    )


def empty_search():
    return {
        "restaurants": [],
        "matching_restaurant_count": 0,
        "matching_dish_count": 0,
        "budget_paise": 60000,
    }


class FakeExecutor:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    async def execute(self, name, arguments):
        self.calls.append((name, arguments))
        return self.outcome


def run(execution, executor):
    progress = []

    async def persist(state):
        progress.append(state)

    result = asyncio.run(
        run_plan(
            execution,
            CommercePlanDriver(executor),
            persist,
        )
    )

    return result, progress


def test_search_quantity_compiled_from_downstream_action():
    filters = compile_discovery(IntentExecution(plan=plan()))

    assert filters.quantity == 2
    assert filters.budget == 500
    assert filters.allergens == ["dairy", "peanut"]
    assert filters.diet == "veg"


def test_no_results_stops_dependent_operations():
    executor = FakeExecutor(ToolOutcome(ok=True, data=empty_search()))

    result, progress = run(
        IntentExecution(plan=plan()),
        executor,
    )

    assert result["execution"].status == "FAILED"
    assert result["execution"].failure_code == "NO_ELIGIBLE_DISH"

    assert result["execution"].cursor == 1

    assert [name for name, _ in executor.calls] == ["search_restaurants"]

    assert any(state.status == "RUNNING" for state in progress)


def test_known_tool_failure_stops_graph():
    executor = FakeExecutor(
        ToolOutcome(
            ok=False,
            error_code="BUDGET_EXCEEDED",
        )
    )

    result, _ = run(
        IntentExecution(plan=plan()),
        executor,
    )

    assert result["execution"].status == "FAILED"
    assert len(executor.calls) == 1


def test_unknown_outcome_stops_without_retry():
    executor = FakeExecutor(
        ToolOutcome(
            ok=False,
            error_code="MCP_TRANSPORT_FAILURE",
            outcome_unknown=True,
        )
    )

    result, _ = run(
        IntentExecution(plan=plan()),
        executor,
    )

    assert result["execution"].status == ("RECONCILIATION_REQUIRED")

    assert len(executor.calls) == 1


def test_unresolved_prior_execution_is_not_replayed():
    execution = start_step(
        IntentExecution(plan=plan()),
        "find",
    )

    execution = fail_step(
        execution,
        code="UNKNOWN_OUTCOME",
        uncertain=True,
    )

    executor = FakeExecutor(ToolOutcome(ok=True, data=empty_search()))

    result, _ = run(execution, executor)

    assert result["execution"].status == ("RECONCILIATION_REQUIRED")

    assert executor.calls == []


def test_unsupported_action_rejected_before_execution():
    proposal = IntentPlan.model_validate(
        {
            "steps": [
                {
                    "id": "view",
                    "action": {"kind": "cart.view"},
                },
                {
                    "id": "remove",
                    "action": {
                        "kind": "cart.remove",
                        "target": {
                            "source": "name",
                            "value": "juice",
                        },
                    },
                },
            ],
        }
    )

    executor = FakeExecutor(ToolOutcome(ok=True, data={}))

    result, _ = run(
        IntentExecution(plan=proposal),
        executor,
    )

    assert result["execution"].failure_code == ("UNSUPPORTED_PLAN_ACTION")

    assert executor.calls == []


def test_graph_rejects_unexpected_tool():
    class InvalidDriver(CommercePlanDriver):
        async def prepare(self, execution):
            return PreparedCall(
                execution.current_step.id,
                "place_order",
                {},
            )

    executor = FakeExecutor(ToolOutcome(ok=True, data={}))

    async def persist(state):
        pass

    with pytest.raises(
        RuntimeError,
        match="Unexpected prepared action",
    ):
        asyncio.run(
            run_plan(
                IntentExecution(plan=plan()),
                InvalidDriver(executor),
                persist,
            )
        )

    assert executor.calls == []
