import asyncio
from types import SimpleNamespace

import pytest

from backend.genie.mcp_client import ToolSpec
from backend.genie.providers.base import ModelError, ModelToolResult
from backend.genie.providers.groq import GroqModelSession


class FakeCompletions:
    def __init__(self, responses):
        self.responses = iter(responses)

    async def create(self, **kwargs):
        assert kwargs["tools"]
        return next(self.responses)


def response(*, calls=None, text=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    tool_calls=calls,
                    content=text,
                )
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=20,
        ),
    )


def call(name="lookup", arguments='{"query":"dosa"}'):
    return SimpleNamespace(
        id="call-1",
        function=SimpleNamespace(
            name=name,
            arguments=arguments,
        ),
    )


def make_model(*responses):
    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(responses)))

    return GroqModelSession(
        client=client,
        model="openai/gpt-oss-120b",
        system_prompt="Use catalogue tools",
        user_prompt="Find dosa",
        tools=[
            ToolSpec(
                name="lookup",
                description="Catalogue lookup",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                    },
                },
            )
        ],
    )


def test_groq_manual_tool_exchange():
    async def scenario():
        model = make_model(
            response(calls=[call()]),
            response(text="Dosa costs INR 272."),
        )

        initial = await model.next_reply()

        assert initial.calls[0].arguments == {"query": "dosa"}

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

        assert "272" in final.text
        assert model.usage().input_tokens == 200
        assert model.usage().output_tokens == 40

    asyncio.run(scenario())


def test_groq_blocks_unauthorized_tools():
    async def scenario():
        model = make_model(
            response(calls=[call(name="place_order")]),
        )

        with pytest.raises(ModelError):
            await model.next_reply()

    asyncio.run(scenario())


def test_groq_rejects_invalid_json():
    async def scenario():
        model = make_model(
            response(calls=[call(arguments="invalid-json")]),
        )

        with pytest.raises(ModelError):
            await model.next_reply()

    asyncio.run(scenario())


def test_groq_blocks_incorrect_tool_response_ids():
    async def scenario():
        model = make_model(response(calls=[call()]))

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
