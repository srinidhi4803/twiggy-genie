import asyncio
from types import SimpleNamespace

from backend.genie.agent_loop import run_model_loop
from backend.genie.executor import ToolOutcome
from backend.genie.providers.base import ModelReply, ModelToolCall


class ScriptedModel:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.results = []
        self.calls = 0

    async def next_reply(self):
        self.calls += 1
        return next(self.replies)

    def submit_results(self, results):
        self.results.extend(results)


class ScriptedExecutor:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.calls = []

    def model_tools(self):
        return [
            SimpleNamespace(name=name)
            for name in (
                "search_restaurants",
                "add_to_cart",
                "update_cart",
                "view_cart",
                "preview_order",
                "track_order",
                "cancel_order",
                "get_menu",
            )
        ]

    async def execute(self, name, arguments):
        self.calls.append((name, arguments))
        return next(self.outcomes)


def call(name, arguments=None, call_id="call-1"):
    return ModelReply(
        calls=(
            ModelToolCall(
                id=call_id,
                name=name,
                arguments=arguments or {},
            ),
        )
    )


def sample_cart():
    return {
        "items": [
            {
                "name": "Masala Dosa",
                "quantity": 1,
                "line_total_paise": 27200,
            }
        ],
        "total_paise": 27200,
        "eta_minutes": 20,
        "checkout_eligible": True,
    }


def test_agent_requests_single_clarification():
    model = ScriptedModel(
        [
            call(
                "ask_clarification",
                {"question": "What kind of food would you prefer?"},
            )
        ]
    )

    executor = ScriptedExecutor([])

    result = asyncio.run(run_model_loop(model, executor))

    assert result.kind == "CLARIFICATION"
    assert result.text.count("?") == 1
    assert executor.calls == []


def test_agent_blocks_order_placement():
    model = ScriptedModel([call("place_order", {"confirmation_id": "fake"})])

    executor = ScriptedExecutor([])

    result = asyncio.run(run_model_loop(model, executor))

    assert result.kind == "TOOL_ERROR"
    assert executor.calls == []


def test_agent_stops_after_checkout_preview():
    model = ScriptedModel(
        [
            call("preview_order"),
            call("place_order"),
        ]
    )

    executor = ScriptedExecutor(
        [
            ToolOutcome(
                ok=True,
                data={
                    "cart": sample_cart(),
                    "checkout_id": "test-checkout",
                    "requires_additional_approval": False,
                },
            )
        ]
    )

    result = asyncio.run(run_model_loop(model, executor))

    assert result.kind == "CHECKOUT_PREVIEW"
    assert "272.00" in result.text
    assert "Reply yes" in result.text
    assert model.calls == 1
    assert len(executor.calls) == 1


def test_agent_never_repeats_uncertain_mutation():
    model = ScriptedModel(
        [
            call("add_to_cart", {"dish_id": "D0001"}),
            call("add_to_cart", {"dish_id": "D0001"}),
        ]
    )

    executor = ScriptedExecutor(
        [
            ToolOutcome(
                ok=False,
                error_code="MCP_TRANSPORT_FAILURE",
                outcome_unknown=True,
            )
        ]
    )

    result = asyncio.run(run_model_loop(model, executor))

    assert result.kind == "RECOVERY_REQUIRED"
    assert len(executor.calls) == 1
    assert model.calls == 1


def test_agent_rejects_parallel_mutations():
    model = ScriptedModel(
        [
            ModelReply(
                calls=(
                    ModelToolCall(
                        id="call-1",
                        name="add_to_cart",
                        arguments={"dish_id": "D0001"},
                    ),
                    ModelToolCall(
                        id="call-2",
                        name="preview_order",
                        arguments={},
                    ),
                )
            ),
            ModelReply(text="Please review your request."),
        ]
    )

    executor = ScriptedExecutor([])

    asyncio.run(run_model_loop(model, executor))

    assert executor.calls == []
    assert len(model.results) == 2


def test_agent_uses_authoritative_cart_total():
    model = ScriptedModel(
        [
            call("view_cart"),
            ModelReply(text="Your total is INR 1."),
        ]
    )

    executor = ScriptedExecutor([ToolOutcome(ok=True, data=sample_cart())])

    result = asyncio.run(run_model_loop(model, executor))

    assert result.kind == "CART"
    assert "272.00" in result.text
    assert "INR 1." not in result.text


def test_agent_caps_model_rounds():
    model = ScriptedModel([call("view_cart", call_id=f"call-{index}") for index in range(10)])

    executor = ScriptedExecutor([ToolOutcome(ok=True, data=sample_cart()) for _ in range(10)])

    result = asyncio.run(run_model_loop(model, executor, max_rounds=3))

    assert result.kind == "LIMIT_REACHED"
    assert len(executor.calls) == 3
