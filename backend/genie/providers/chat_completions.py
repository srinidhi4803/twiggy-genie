import asyncio
import json
import logging

from groq import APIConnectionError as GroqConnectionError
from groq import APIStatusError as GroqStatusError
from openai import APIConnectionError as OpenAIConnectionError
from openai import APIStatusError as OpenAIStatusError

from backend.genie.providers.base import (
    ModelError,
    ModelReply,
    ModelToolCall,
    ModelToolResult,
)
from backend.genie.providers.schema import provider_schema
from backend.genie.schemas import UsageMetrics


class ChatCompletionsModelSession:
    def __init__(
        self,
        client,
        model,
        system_prompt,
        user_prompt,
        tools,
        *,
        provider="groq",
        timeout_seconds=45,
        max_output_tokens=1024,
        response_format=None,
        reasoning_effort=None,
    ):
        self.client = client
        self.model = model
        self.provider = provider
        self.timeout_seconds = timeout_seconds
        self.max_output_tokens = max_output_tokens
        self.response_format = response_format
        self.reasoning_effort = reasoning_effort

        if response_format is not None and tools:
            raise ModelError(
                "MODEL_OUTPUT_MODE_CONFLICT",
                "Structured JSON and tool execution cannot be combined",
            )

        self.messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        self.tools = [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": provider_schema(spec.input_schema),
                },
            }
            for spec in tools
        ]

        self.allowed_names = {spec.name for spec in tools}

        self.pending = {}
        self.seen_ids = set()
        self.finished = False
        self.input_tokens = 0
        self.output_tokens = 0
        self.usage_complete = True

    def usage(self):
        return UsageMetrics(
            model_provider=self.provider,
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

        options = {
            "model": self.model,
            "messages": self.messages,
            (
                "max_tokens" if self.provider == "ollama" else "max_completion_tokens"
            ): self.max_output_tokens,
        }

        if self.tools:
            options["tools"] = self.tools
            options["tool_choice"] = "auto"

        if self.response_format is not None:
            options["response_format"] = self.response_format

        if self.reasoning_effort is not None:
            options["reasoning_effort"] = self.reasoning_effort

        if self.provider == "ollama":
            options["temperature"] = 0

        if self.provider == "groq" and self.model.startswith("openai/gpt-oss"):
            options["reasoning_effort"] = "low"

        try:
            async with asyncio.timeout(self.timeout_seconds):
                response = await self.client.chat.completions.create(**options)

        except (GroqStatusError, OpenAIStatusError) as exc:
            self.usage_complete = False

            body = exc.body if isinstance(exc.body, dict) else {}
            details = body.get("error", body)
            if not isinstance(details, dict):
                details = {}

            logging.getLogger(__name__).warning(
                "Provider failure: provider=%s model=%s status=%s "
                "code=%s type=%s failed_generation=%s",
                self.provider,
                self.model,
                exc.status_code,
                details.get("code"),
                details.get("type"),
                bool(details.get("failed_generation")),
            )
            if exc.status_code == 429:
                code = "MODEL_RATE_LIMIT"
            elif exc.status_code >= 500:
                code = "MODEL_UNAVAILABLE"
            else:
                code = "MODEL_PROVIDER_ERROR"

            raise ModelError(
                code,
                f"{self.provider} returned HTTP {exc.status_code}",
            ) from None

        except (GroqConnectionError, OpenAIConnectionError, TimeoutError):
            self.usage_complete = False
            raise ModelError(
                "MODEL_CONNECTION_FAILURE",
                f"{self.provider} could not complete the request",
            ) from None

        usage = response.usage

        if usage is not None:
            self.input_tokens += usage.prompt_tokens
            self.output_tokens += usage.completion_tokens
        else:
            self.usage_complete = False

        if not response.choices:
            raise ModelError(
                "EMPTY_MODEL_RESPONSE",
                "The model returned no choices",
            )

        choice = response.choices[0]

        if getattr(choice, "finish_reason", None) == "length":
            raise ModelError(
                "MODEL_OUTPUT_LIMIT",
                "Model output exceeded the configured limit",
            )

        message = choice.message

        if getattr(message, "refusal", None):
            raise ModelError(
                "MODEL_REFUSAL",
                "Model declined to process this request",
            )
        calls = []
        current_ids = set()
        assistant_calls = []

        for call in message.tool_calls or []:
            call_id = call.id
            name = call.function.name

            try:
                arguments = json.loads(call.function.arguments)
            except (ValueError, TypeError):
                raise ModelError(
                    "INVALID_MODEL_TOOL_CALL",
                    "Tool arguments were not valid JSON",
                ) from None

            if (
                not call_id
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

            assistant_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": call.function.arguments,
                    },
                }
            )

        if calls:
            self.messages.append(
                {
                    "role": "assistant",
                    "content": message.content or "",
                    "tool_calls": assistant_calls,
                }
            )

            self.pending = {call.id: call.name for call in calls}

            self.seen_ids.update(current_ids)

            return ModelReply(calls=tuple(calls))

        if not message.content or not message.content.strip():
            raise ModelError(
                "EMPTY_MODEL_RESPONSE",
                "The model returned no usable response",
            )

        self.finished = True

        return ModelReply(text=message.content.strip())

    def submit_results(self, results: list[ModelToolResult]):
        received = {result.id: result.name for result in results}

        if not self.pending or len(received) != len(results) or received != self.pending:
            raise ModelError(
                "MODEL_RESULT_MISMATCH",
                "Tool responses do not match pending model calls",
            )

        messages = [
            {
                "role": "tool",
                "tool_call_id": result.id,
                "content": json.dumps(
                    result.data,
                    ensure_ascii=False,
                    allow_nan=False,
                ),
            }
            for result in results
        ]

        self.messages.extend(messages)
        self.pending.clear()
