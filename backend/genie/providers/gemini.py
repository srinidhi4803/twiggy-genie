import asyncio
import json
from contextlib import asynccontextmanager

from google import genai
from google.genai import types
from google.genai.errors import APIError

from backend.config import get_settings
from backend.genie.mcp_client import ToolSpec
from backend.genie.providers.base import (
    ModelError,
    ModelReply,
    ModelToolCall,
    ModelToolResult,
)
from backend.genie.providers.schema import provider_schema
from backend.genie.schemas import UsageMetrics


def tool_declaration(specification: ToolSpec) -> dict:
    return {
        "type": "function",
        "name": specification.name,
        "description": specification.description,
        "parameters": provider_schema(specification.input_schema),
    }


class GeminiModelSession:
    def __init__(
        self,
        client,
        model: str,
        system_prompt: str,
        user_prompt: str,
        tools: list[ToolSpec],
    ):
        self.client = client
        self.model = model
        self.system_prompt = system_prompt

        self.tools = [tool_declaration(specification) for specification in tools]

        self.allowed_names = {specification.name for specification in tools}

        self.history = [
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": user_prompt,
                    }
                ],
            }
        ]

        self.pending = {}
        self.seen_ids = set()
        self.finished = False
        self.input_tokens = 0
        self.output_tokens = 0
        self.usage_complete = True

    def add_usage(self, response):
        usage = getattr(response, "usage", None)

        incoming = getattr(usage, "total_input_tokens", None)
        outgoing = getattr(usage, "total_output_tokens", None)
        thoughts = getattr(usage, "total_thought_tokens", None)

        if incoming is None or outgoing is None:
            self.usage_complete = False
            return

        self.input_tokens += incoming
        self.output_tokens += outgoing + (thoughts or 0)

    def usage(self):
        return UsageMetrics(
            model_provider="gemini",
            model_name=self.model,
            input_tokens=(self.input_tokens if self.usage_complete else None),
            output_tokens=(self.output_tokens if self.usage_complete else None),
        )

    async def next_reply(self):
        if self.pending or self.finished:
            raise ModelError(
                "MODEL_SEQUENCE_ERROR",
                "Model session cannot advance in its current state",
            )

        try:
            async with asyncio.timeout(65):
                response = await self.client.interactions.create(
                    model=self.model,
                    system_instruction=self.system_prompt,
                    store=False,
                    input=self.history,
                    tools=self.tools,
                    generation_config={
                        "thinking_level": "low",
                        "max_output_tokens": 2048,
                    },
                )

        except APIError as exc:
            code = "MODEL_RATE_LIMIT" if exc.code == 429 else "MODEL_PROVIDER_ERROR"

            raise ModelError(
                code,
                f"The model provider returned HTTP {exc.code}",
            ) from None

        except TimeoutError:
            raise ModelError(
                "MODEL_TIMEOUT",
                "The model request timed out",
            ) from None

        except Exception as exc:  # noqa: BLE001 - Normalize provider boundary errors.
            status = getattr(
                exc,
                "status_code",
                getattr(exc, "code", None),
            )

            if status == 429:
                code = "MODEL_RATE_LIMIT"
            elif (isinstance(status, int) and 500 <= status <= 599) or type(
                exc
            ).__name__ == "InternalServerError":
                code = "MODEL_UNAVAILABLE"
            else:
                code = "MODEL_PROVIDER_ERROR"

            raise ModelError(
                code,
                f"Model provider request failed: {type(exc).__name__}",
            ) from None

        self.add_usage(response)

        calls = []
        current_ids = set()

        for step in response.steps or []:
            if step.type != "function_call":
                continue

            call_id = step.id
            name = step.name
            arguments = step.arguments

            if (
                not isinstance(call_id, str)
                or not call_id
                or call_id in self.seen_ids
                or call_id in current_ids
                or name not in self.allowed_names
                or not isinstance(arguments, dict)
            ):
                raise ModelError(
                    "INVALID_MODEL_TOOL_CALL",
                    "The model returned an invalid tool call",
                )

            current_ids.add(call_id)

            calls.append(
                ModelToolCall(
                    id=call_id,
                    name=name,
                    arguments=arguments,
                )
            )

        if calls:
            # Preserve provider-specific thought signatures in memory.
            # These steps are never exposed to users or persisted in logs.
            self.history.extend(step.model_dump() for step in response.steps)

            self.pending = {call.id: call.name for call in calls}

            self.seen_ids.update(current_ids)

            return ModelReply(calls=tuple(calls))

        text = response.output_text

        if not isinstance(text, str) or not text.strip():
            raise ModelError(
                "EMPTY_MODEL_RESPONSE",
                "The model returned no usable response",
            )

        self.finished = True

        return ModelReply(text=text.strip())

    def submit_results(self, results: list[ModelToolResult]):
        received = {result.id: result.name for result in results}

        if not self.pending or len(received) != len(results) or received != self.pending:
            raise ModelError(
                "MODEL_RESULT_MISMATCH",
                "Tool responses do not match pending model calls",
            )

        steps = [
            {
                "type": "function_result",
                "name": result.name,
                "call_id": result.id,
                "result": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            result.data,
                            ensure_ascii=False,
                            allow_nan=False,
                        ),
                    }
                ],
            }
            for result in results
        ]

        self.history.extend(steps)
        self.pending.clear()


@asynccontextmanager
async def open_model_session(
    *,
    system_prompt: str,
    user_prompt: str,
    tools: list[ToolSpec],
):
    settings = get_settings()

    if settings.genie_model_provider != "gemini":
        raise ModelError(
            "MODEL_PROVIDER_UNAVAILABLE",
            "The configured model provider is not implemented",
        )

    if settings.gemini_api_key is None:
        raise ModelError(
            "MODEL_NOT_CONFIGURED",
            "Gemini credentials are not configured",
        )

    async with genai.Client(
        api_key=settings.gemini_api_key.get_secret_value(),
        http_options=types.HttpOptions(
            timeout=60000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    ).aio as client:
        yield GeminiModelSession(
            client=client,
            model=settings.genie_model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tools=tools,
        )
