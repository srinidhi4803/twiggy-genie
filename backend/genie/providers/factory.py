from contextlib import asynccontextmanager

from groq import AsyncGroq
from openai import AsyncOpenAI

from backend.config import get_settings
from backend.genie.providers.base import ModelError
from backend.genie.providers.chat_completions import (
    ChatCompletionsModelSession,
)
from backend.genie.providers.gemini import (
    open_model_session as open_gemini_session,
)
from backend.genie.providers.groq import GroqModelSession
from backend.genie.providers.schema import GROQ_STRICT_JSON_MODELS


@asynccontextmanager
async def open_model_session(
    *,
    system_prompt,
    user_prompt,
    tools,
    response_format=None,
    reasoning_effort=None,
):
    settings = get_settings()

    supports_structured_output = settings.genie_model_provider == "ollama" or (
        settings.genie_model_provider == "groq"
        and settings.genie_model_name in GROQ_STRICT_JSON_MODELS
    )

    if (
        response_format is not None or reasoning_effort is not None
    ) and not supports_structured_output:
        raise ModelError(
            "UNSUPPORTED_MODEL_OPTION",
            "Structured output is unavailable for the configured model",
        )

    if settings.genie_model_provider == "gemini":
        async with open_gemini_session(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tools=tools,
        ) as model:
            yield model

    elif settings.genie_model_provider == "groq":
        if settings.groq_api_key is None:
            raise ModelError(
                "MODEL_NOT_CONFIGURED",
                "Groq credentials are not configured",
            )

        async with AsyncGroq(
            api_key=settings.groq_api_key.get_secret_value(),
            timeout=40.0,
            max_retries=0,
        ) as client:
            yield GroqModelSession(
                client=client,
                model=settings.genie_model_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tools=tools,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
            )

    elif settings.genie_model_provider in {"ollama", "openai"}:
        provider = settings.genie_model_provider

        if provider == "ollama":
            # Never forward the paid OpenAI key to a local server.
            api_key = "ollama"
            base_url = settings.ollama_base_url
            timeout = 70.0
        else:
            if settings.openai_api_key is None:
                raise ModelError(
                    "MODEL_NOT_CONFIGURED",
                    "OpenAI credentials are not configured",
                )

            api_key = settings.openai_api_key.get_secret_value()
            base_url = "https://api.openai.com/v1"
            timeout = 40.0

        async with AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=0,
        ) as client:
            yield ChatCompletionsModelSession(
                client=client,
                model=settings.genie_model_name,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tools=tools,
                provider=provider,
                timeout_seconds=timeout + 5,
                response_format=response_format,
                reasoning_effort=reasoning_effort,
            )

    else:
        raise ModelError(
            "MODEL_PROVIDER_UNAVAILABLE",
            "Configured provider is not supported",
        )
