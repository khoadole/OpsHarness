"""Provider contract: a provider turns agent state into one raw decision."""

import json
from dataclasses import dataclass
from typing import Protocol

from pydantic import ValidationError

from app.agent.state import AgentState
from app.schemas import DECISION_ADAPTER, FinalDecision, ToolCallDecision
from app.tools.registry import describe_validation_error


@dataclass(frozen=True)
class ProviderReply:
    raw: object
    """Unvalidated decision object; the harness parses it with `parse_decision`."""
    call_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None


class ProviderError(Exception):
    """Transport or service failure. Retryable errors are retried by the harness."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class MalformedResponse(Exception):
    """The provider answered, but not with exactly one usable decision."""


class Provider(Protocol):
    name: str

    async def decide(self, state: AgentState) -> ProviderReply: ...


def parse_decision(raw: object) -> ToolCallDecision | FinalDecision:
    """Validate a raw decision; raise MalformedResponse with a short reason."""
    try:
        return DECISION_ADAPTER.validate_python(raw)
    except ValidationError as exc:
        raise MalformedResponse(describe_validation_error(exc)) from exc


def preview(raw: object, limit: int = 300) -> str:
    try:
        text = json.dumps(raw, default=str)
    except (TypeError, ValueError):
        text = repr(raw)
    return text[:limit]
