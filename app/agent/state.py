"""In-memory agent state. The database layer persists exactly these objects."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4

from app.schemas import IncidentDraft, RunResult


class RunStatus(StrEnum):
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"


class TerminationReason(StrEnum):
    FINAL_ANSWER = "FINAL_ANSWER"
    INCIDENT_CREATED = "INCIDENT_CREATED"
    APPROVAL_REJECTED = "APPROVAL_REJECTED"
    APPROVAL_EXPIRED = "APPROVAL_EXPIRED"
    STEP_LIMIT = "STEP_LIMIT"
    TIME_LIMIT = "TIME_LIMIT"
    REPEATED_ACTION = "REPEATED_ACTION"
    INVALID_DECISIONS = "INVALID_DECISIONS"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    INTERRUPTED = "INTERRUPTED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class ExecutionStep:
    """One model decision and, for read tools, its observation."""

    ordinal: int
    created_at: datetime
    id: str = field(default_factory=lambda: new_id("step"))
    decision: dict[str, Any] | None = None
    tool_name: str | None = None
    arguments: dict[str, Any] | None = None
    call_id: str | None = None
    observation: dict[str, Any] | None = None
    error_code: str | None = None
    llm_attempts: int = 0
    tool_attempts: int = 0
    duration_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None


@dataclass
class PendingApproval:
    """An immutable incident draft waiting for an operator decision."""

    id: str
    step_id: str
    payload: IncidentDraft
    created_at: datetime
    expires_at: datetime
    status: ApprovalStatus = ApprovalStatus.PENDING
    decided_at: datetime | None = None


@dataclass
class AgentState:
    objective: str
    created_at: datetime
    id: str = field(default_factory=lambda: new_id("run"))
    status: RunStatus = RunStatus.RUNNING
    termination_reason: TerminationReason | None = None
    active_ms: int = 0
    steps: list[ExecutionStep] = field(default_factory=list)
    approval: PendingApproval | None = None
    result: RunResult | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        self.updated_at = self.updated_at or self.created_at

    @property
    def step_count(self) -> int:
        return len(self.steps)

    def add_step(self, now: datetime) -> ExecutionStep:
        step = ExecutionStep(ordinal=self.step_count + 1, created_at=now)
        self.steps.append(step)
        self.updated_at = now
        return step

    def finish(
        self,
        status: RunStatus,
        reason: TerminationReason,
        now: datetime,
        result: RunResult | None = None,
    ) -> None:
        self.status = status
        self.termination_reason = reason
        self.result = result
        self.updated_at = now
