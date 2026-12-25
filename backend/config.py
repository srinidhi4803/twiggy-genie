from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: SecretStr
    genie_confirmation_key: SecretStr | None = None

    genie_structured_workflows: bool = False
    genie_goal_compiler: bool = False
    genie_model_provider: str = "groq"
    genie_model_name: str = "openai/gpt-oss-120b"
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    genie_mcp_url: str = "http://127.0.0.1:8000/mcp"

    mcp_allowed_hosts: list[str] = Field(
        default_factory=lambda: [
            "127.0.0.1",
            "127.0.0.1:*",
            "localhost",
            "localhost:*",
            "[::1]",
            "[::1]:*",
        ]
    )

    mcp_allowed_origins: list[str] = Field(default_factory=list)
    mcp_group_orders_enabled: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
