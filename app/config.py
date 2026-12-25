import re
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration read from environment variables and an optional .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", frozen=True)

    llm_provider: Literal["mock", "openai"] = "mock"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-5.4-mini"

    database_url: str = "sqlite:///./agent.db"
    data_dir: Path = Path("data")

    max_agent_steps: int = Field(default=10, ge=1)
    max_execution_seconds: float = Field(default=120, gt=0)
    tool_timeout_seconds: float = Field(default=5, gt=0)
    llm_timeout_seconds: float = Field(default=30, gt=0)
    max_retries: int = Field(default=2, ge=0)
    approval_ttl_seconds: int = Field(default=3600, gt=0)
    log_level: str = "INFO"


SECRET_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")


def scrub_secrets(text: str) -> str:
    """Mask anything shaped like an OpenAI API key."""
    return SECRET_PATTERN.sub("[REDACTED]", text)
