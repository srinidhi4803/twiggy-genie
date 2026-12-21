from contextlib import asynccontextmanager

from groq import AsyncGroq

from backend.config import get_settings
from backend.genie.providers.base import ModelError
from backend.genie.providers.gemini import (
    open_model_session as open_gemini_session,
)
from backend.genie.providers.groq import GroqModelSession


@asynccontextmanager
async def open_model_session(
    *,
    system_prompt,
    user_prompt,
    tools,
):
    settings = get_settings()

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
            )

    else:
        raise ModelError(
            "MODEL_PROVIDER_UNAVAILABLE",
            "Configured provider is not supported",
        )
