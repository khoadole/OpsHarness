import pytest
from pydantic import ValidationError

from app.config import Settings


def test_defaults_run_offline() -> None:
    settings = Settings(_env_file=None)
    assert settings.llm_provider == "mock"
    assert settings.openai_api_key is None
    assert settings.max_agent_steps == 10
    assert settings.max_retries == 2


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_AGENT_STEPS", "3")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret")
    settings = Settings(_env_file=None)
    assert settings.max_agent_steps == 3
    assert "sk-test-secret" not in repr(settings)


def test_rejects_invalid_limits() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, max_agent_steps=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_provider="anthropic")
