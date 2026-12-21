import asyncio
from types import SimpleNamespace

import pytest

from backend.genie.mcp_client import ToolSpec
from backend.genie.providers.base import ModelError, ModelToolResult
from backend.genie.providers.gemini import (
    GeminiModelSession,
)


class FakeStep(SimpleNamespace):
    def model_dump(self):
        return vars(self).copy()


class FakeInteractions:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return next(self.responses)


def response(*, steps=None, text=None):
    return SimpleNamespace(
        steps=steps or [],
        output_text=text,
        usage=SimpleNamespace(
            total_input_tokens=100,
            total_output_tokens=20,
            total_thought_tokens=10,
        ),
    )


def tool_call(name="lookup", call_id="call-1"):
    return FakeStep(
        type="function_call",
        id=call_id,
        name=name,
        arguments={"query": "dosa"},
        signature="provider-state",
    )


def make_model(*responses):
    interactions = FakeInteractions(responses)

    model = GeminiModelSession(
        client=SimpleNamespace(interactions=interactions),
        model="test-model",
        system_prompt="Use catalogue data only",
        user_prompt="Find dosa",
        tools=[
            ToolSpec(
                name="lookup",
                description="Lookup catalogue entry",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                    },
                    "required": ["query"],
                },
            )
        ],
    )

    return model, interactions


def test_provider_expands_schema_references():
    schema = {
        "$defs": {
            "Constraints": {
                "type": "object",
                "properties": {
                    "budget": {"type": "integer"},
                },
            },
        },
        "type": "object",
        "properties": {
            "constraints": {
                "$ref": "#/$defs/Constraints",
            },
        },
    }

    result = provider_schema(schema)

    assert "$defs" not in result
    assert result["properties"]["constraints"]["type"] == "object"
    assert "$defs" in schema


def test_provider_blocks_external_schema_reference():
    with pytest.raises(ModelError):
        provider_schema({"$ref": "https://example.invalid/schema"})


def test_provider_preserves_tool_call_state_and_usage():
    async def scenario():
        model, interactions = make_model(
            response(steps=[tool_call()]),
            response(text="Dosa costs INR 272."),
        )

        initial = await model.next_reply()
        assert initial.calls[0].name == "lookup"

        model.submit_results(
            [
                ModelToolResult(
                    id="call-1",
                    name="lookup",
                    data={"price": 272},
                )
            ]
        )

        final = await model.next_reply()

        assert final.text == "Dosa costs INR 272."
        assert model.usage().input_tokens == 200
        assert model.usage().output_tokens == 60

        assert interactions.requests[0]["store"] is False
        assert model.history[1]["signature"] == "provider-state"

    asyncio.run(scenario())


def test_provider_rejects_unauthorized_tool_call():
    async def scenario():
        model, _ = make_model(
            response(steps=[tool_call(name="place_order")]),
        )

        with pytest.raises(ModelError):
            await model.next_reply()

    asyncio.run(scenario())


def test_provider_rejects_duplicate_call_ids():
    async def scenario():
        model, _ = make_model(
            response(steps=[tool_call(), tool_call()]),
        )

        with pytest.raises(ModelError):
            await model.next_reply()

    asyncio.run(scenario())


def test_provider_requires_matching_results():
    async def scenario():
        model, _ = make_model(
            response(steps=[tool_call()]),
        )

        await model.next_reply()

        with pytest.raises(ModelError):
            await model.next_reply()

        with pytest.raises(ModelError):
            model.submit_results(
                [
                    ModelToolResult(
                        id="wrong-id",
                        name="lookup",
                        data={},
                    )
                ]
            )

    asyncio.run(scenario())


from backend.genie.providers.schema import provider_schema
