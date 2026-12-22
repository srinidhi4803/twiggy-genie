from backend.genie.providers.chat_completions import (
    ChatCompletionsModelSession,
)


class GroqModelSession(ChatCompletionsModelSession):
    """Groq provider using the shared chat completions adapter."""
