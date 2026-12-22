import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from backend.genie.mcp_client import ToolSpec
from backend.genie.providers.base import ModelError, ModelToolResult
from backend.genie.providers.chat_completions import (
    ChatCompletionsModelSession,
)
from backend.genie.providers.factory import open_model_session


@pytest.mark.parametrize("provider", ["ollama", "openai"])
def test_shared_provider_tool_exchange(provider):
    requests = []

    class Completions:
        async def create(self, **kwargs):
            requests.append(kwargs.copy())

            if len(requests) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="call-test",
                            function=SimpleNamespace(
                                name="lookup",
                                arguments='{"query":"dosa"}',
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(
                    content="Dosa costs INR 272.",
                    tool_calls=[],
                )

                assert kwargs["messages"][-1]["role"] == "tool"
                assert kwargs["messages"][-1]["tool_call_id"] == "call-test"

            return SimpleNamespace(
                choices=[SimpleNamespace(message=message)],
                usage=SimpleNamespace(
                    prompt_tokens=100,
                    completion_tokens=20,
                ),
            )

    async def scenario():
        client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))

        model = ChatCompletionsModelSession(
            client=client,
            model="fixture-model",
            system_prompt="Use tools",
            user_prompt="Find dosa",
            tools=[
                ToolSpec(
                    name="lookup",
                    description="Look up a dish",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                        },
                    },
                ),
            ],
            provider=provider,
        )

        initial = await model.next_reply()
        assert initial.calls[0].arguments == {"query": "dosa"}

        model.submit_results(
            [
                ModelToolResult(
                    id="call-test",
                    name="lookup",
                    data={"price": 272},
                ),
            ]
        )

        final = await model.next_reply()
        assert "272" in final.text

        usage = model.usage()

        assert usage.model_provider == provider
        assert usage.input_tokens == 200
        assert usage.output_tokens == 40

        token_parameter = "max_tokens" if provider == "ollama" else "max_completion_tokens"

        assert requests[0][token_parameter] == 1024

    asyncio.run(scenario())


@pytest.mark.parametrize("provider", ["ollama", "openai"])
def test_provider_credential_isolation(monkeypatch, provider):
    captured = {}

    settings = SimpleNamespace(
        genie_model_provider=provider,
        genie_model_name="fixture-model",
        ollama_base_url="http://localhost:11434/v1",
        openai_api_key=SecretStr("fixture-only-secret"),
    )

    @asynccontextmanager
    async def fake_client(**kwargs):
        captured.update(kwargs)
        yield object()

    monkeypatch.setattr(
        "backend.genie.providers.factory.get_settings",
        lambda: settings,
    )

    monkeypatch.setattr(
        "backend.genie.providers.factory.AsyncOpenAI",
        fake_client,
    )

    async def scenario():
        async with open_model_session(
            system_prompt="Test",
            user_prompt="Test",
            tools=[],
        ) as model:
            assert model.usage().model_provider == provider

    asyncio.run(scenario())

    assert captured["max_retries"] == 0

    if provider == "ollama":
        assert captured["api_key"] == "ollama"
        assert captured["base_url"] == "http://localhost:11434/v1"
    else:
        assert captured["api_key"] == "fixture-only-secret"
        assert captured["base_url"] == "https://api.openai.com/v1"


def test_openai_requires_credentials(monkeypatch):
    monkeypatch.setattr(
        "backend.genie.providers.factory.get_settings",
        lambda: SimpleNamespace(
            genie_model_provider="openai",
            openai_api_key=None,
        ),
    )

    async def scenario():
        with pytest.raises(ModelError) as error:
            async with open_model_session(
                system_prompt="Test",
                user_prompt="Test",
                tools=[],
            ):
                pytest.fail("Provider should not start")

        assert error.value.code == "MODEL_NOT_CONFIGURED"

    asyncio.run(scenario())
