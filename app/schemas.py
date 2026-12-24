"""Pydantic contracts shared by tools, the harness and the HTTP API."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, TypeAdapter

Severity = Literal["P1", "P2", "P3", "P4"]
ServiceState = Literal["healthy", "degraded", "down"]

MAX_SEARCH_RESULTS = 5
EXCERPT_CHARS = 300


class ErrorCode(StrEnum):
    """Typed error codes recorded on steps and returned to the model as observations."""

    INVALID_DECISION = "INVALID_DECISION"
    UNKNOWN_TOOL = "UNKNOWN_TOOL"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    INVALID_TOOL_OUTPUT = "INVALID_TOOL_OUTPUT"
    TOOL_ERROR = "TOOL_ERROR"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"
    SERVICE_NOT_FOUND = "SERVICE_NOT_FOUND"
    REPEATED_ACTION = "REPEATED_ACTION"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    TIME_LIMIT = "TIME_LIMIT"


class StrictModel(BaseModel):
    """Rejects unknown fields and strips surrounding whitespace from strings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, frozen=True)


def _normalize_name(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


# Pydantic checks `pattern` before `to_lower`, so normalize in a before-validator.
ServiceName = Annotated[
    str,
    BeforeValidator(_normalize_name),
    StringConstraints(min_length=1, max_length=64, pattern=r"^[a-z0-9-]+$"),
]


# Fixture records


class Runbook(StrictModel):
    id: str = Field(pattern=r"^kb-\d{3}$")
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=1000)


class ServiceStatus(StrictModel):
    service_name: ServiceName
    status: ServiceState
    error_rate: float = Field(ge=0, le=1)
    latency_ms: int = Field(ge=0)


# search_knowledge_base


class SearchInput(StrictModel):
    query: str = Field(min_length=1, max_length=256)


class SearchHit(StrictModel):
    id: str
    title: str
    excerpt: str = Field(max_length=EXCERPT_CHARS)


class SearchOutput(StrictModel):
    results: list[SearchHit] = Field(max_length=MAX_SEARCH_RESULTS)


# get_service_status


class ServiceStatusInput(StrictModel):
    service_name: ServiceName


# create_incident


class IncidentDraft(StrictModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    severity: Severity


class IncidentReceipt(StrictModel):
    incident_id: str
    approval_id: str
    severity: Severity
    created_at: datetime


# Model decisions: exactly one normalized object per turn


class ToolCallDecision(StrictModel):
    type: Literal["tool_call"]
    name: str = Field(min_length=1, max_length=64)
    arguments: dict[str, Any]


class FinalDecision(StrictModel):
    type: Literal["final"]
    answer: str = Field(min_length=1, max_length=4000)


Decision = Annotated[ToolCallDecision | FinalDecision, Field(discriminator="type")]
DECISION_ADAPTER: TypeAdapter[ToolCallDecision | FinalDecision] = TypeAdapter(Decision)


class RunResult(StrictModel):
    """Terminal outcome. Only the server sets `incident`, from a committed row."""

    answer: str | None = None
    incident: IncidentReceipt | None = None
