"""Safety rules: when the loop must stop, and how a human decision is applied."""

from datetime import datetime
from typing import Any, Literal

import structlog
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

from app.agent.state import AgentState, ApprovalStatus, RunStatus, TerminationReason
from app.database import ApprovalRow, Database, RunRow, execute_update, expire_approval
from app.schemas import ErrorCode, IncidentDraft, RunResult
from app.tools.executor import Budget
from app.tools.implementations import create_incident

logger = structlog.get_logger("opsharness.policy")

INVALID_DECISION_CODES = frozenset(
    {ErrorCode.INVALID_DECISION, ErrorCode.UNKNOWN_TOOL, ErrorCode.INVALID_ARGUMENTS}
)


def limit_reached(state: AgentState, max_steps: int, budget: Budget) -> TerminationReason | None:
    """Checked before every model call, so the cap is never exceeded."""
    if state.step_count >= max_steps:
        return TerminationReason.STEP_LIMIT
    if budget.expired():
        return TerminationReason.TIME_LIMIT
    return None


def previous_decision_invalid(state: AgentState) -> bool:
    """True when the step before the current one was also rejected as invalid."""
    return len(state.steps) >= 2 and state.steps[-2].error_code in INVALID_DECISION_CODES


def is_repeated_call(state: AgentState, tool_name: str, arguments: dict[str, Any]) -> bool:
    """Block a third identical read when the two previous ones returned the same observation."""
    previous = state.steps[:-1][-2:]
    if len(previous) < 2:
        return False
    same_call = all(s.tool_name == tool_name and s.arguments == arguments for s in previous)
    return same_call and previous[0].observation == previous[1].observation


# Human approval


Decision = Literal["approve", "reject"]


class DecisionError(Exception):
    """Base class for approval decisions the API reports as client or server errors."""


class ApprovalNotFound(DecisionError):
    pass


class DecisionConflict(DecisionError):
    pass


class ApprovalExpired(DecisionError):
    pass


class PersistenceUnavailable(DecisionError):
    """The decision was not committed. The approval is still PENDING and may be retried."""


def decide_approval(
    db: Database, run_id: str, approval_id: str, decision: Decision, now: datetime
) -> AgentState:
    """Apply an operator decision exactly once and return the resulting run.

    Order of checks: ownership, existing decision (identical replays succeed), expiry,
    then a guarded PENDING -> decided update. Approval inserts the incident in the same
    transaction, so the incident and the decision commit together or not at all.
    """
    target = ApprovalStatus.APPROVED if decision == "approve" else ApprovalStatus.REJECTED
    log = logger.bind(run_id=run_id, approval_id=approval_id, decision=decision)
    try:
        outcome = _decide(db, run_id, approval_id, target, now)
    except SQLAlchemyError as exc:
        # Either rolled back or the commit outcome is unknown: trust only what was stored.
        log.warning("approval_commit_failed", error=type(exc).__name__)
        if not _is_committed(db, approval_id, target):
            raise PersistenceUnavailable("Decision not recorded; retry later.") from exc
        outcome = "decided"
    if outcome == "expired":
        log.info("approval_expired")
        raise ApprovalExpired("The approval expired. Start a new run.")
    log.info("approval_decided", outcome=outcome)
    state = db.load_state(run_id)
    if state is None:  # pragma: no cover - the run row was just read
        raise ApprovalNotFound(run_id)
    return state


def _decide(
    db: Database, run_id: str, approval_id: str, target: ApprovalStatus, now: datetime
) -> str:
    with db.sessions.begin() as session:
        approval = session.get(ApprovalRow, approval_id)
        if approval is None or approval.run_id != run_id:
            raise ApprovalNotFound("No such approval for this run.")
        if approval.status == target:
            return "replay"
        if approval.status == ApprovalStatus.EXPIRED:
            raise ApprovalExpired("The approval expired. Start a new run.")
        if approval.status != ApprovalStatus.PENDING:
            raise DecisionConflict(f"The approval was already {approval.status.lower()}.")
        if now >= approval.expires_at:
            expire_approval(session, approval, now)
            return "expired"

        run = session.get(RunRow, run_id)
        if run is None or run.status != RunStatus.WAITING_APPROVAL:
            raise DecisionConflict("The run is not waiting for approval.")
        claimed = execute_update(
            session,
            update(ApprovalRow)
            .where(ApprovalRow.id == approval_id, ApprovalRow.status == ApprovalStatus.PENDING)
            .values(status=target, decided_at=now),
        )
        if claimed != 1:
            raise DecisionConflict("The approval was decided concurrently.")

        if target is ApprovalStatus.APPROVED:
            draft = IncidentDraft.model_validate(approval.payload_json)
            receipt = create_incident(session, approval_id, draft, now)
            answer = f"Created incident {receipt.incident_id} ({receipt.severity})."
            run.status = RunStatus.COMPLETED
            run.termination_reason = TerminationReason.INCIDENT_CREATED
            run.result_json = RunResult(answer=answer, incident=receipt).model_dump(mode="json")
        else:
            run.status = RunStatus.REJECTED
            run.termination_reason = TerminationReason.APPROVAL_REJECTED
        run.updated_at = now
        return "decided"


def _is_committed(db: Database, approval_id: str, target: ApprovalStatus) -> bool:
    try:
        with db.sessions.begin() as session:
            approval = session.get(ApprovalRow, approval_id)
            return approval is not None and approval.status == target
    except SQLAlchemyError:
        return False
