"""Human approval: exactly-once incident creation (T17-T22, T30)."""

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.agent import policy
from app.agent.harness import Harness
from app.agent.policy import (
    ApprovalExpired,
    ApprovalNotFound,
    Decision,
    DecisionConflict,
    PersistenceUnavailable,
    decide_approval,
)
from app.agent.state import AgentState, ApprovalStatus, RunStatus, TerminationReason, utcnow
from app.config import Settings
from app.database import Database, IncidentRow
from app.llm.mock import RuleBasedProvider, ScriptedProvider, final, tool_call
from app.tools.implementations import Fixtures, create_incident
from tests.conftest import new_state

DEGRADED = "Check payment-service and open an incident if it is unhealthy."


def incident_count(db: Database) -> int:
    with db.sessions.begin() as session:
        return session.scalar(select(func.count()).select_from(IncidentRow)) or 0


async def persisted_run(
    db: Database, fixtures: Fixtures, settings: Settings, provider: Any | None = None
) -> AgentState:
    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    harness = Harness(provider or RuleBasedProvider(), fixtures, settings, checkpoint=checkpoint)
    return await harness.run(new_state(DEGRADED))


@pytest.fixture
async def waiting(db: Database, fixtures: Fixtures, settings: Settings) -> AgentState:
    state = await persisted_run(db, fixtures, settings)
    assert state.status is RunStatus.WAITING_APPROVAL and state.approval is not None
    return state


def approval_id(state: AgentState) -> str:
    assert state.approval is not None
    return state.approval.id


async def test_no_incident_before_approval(db: Database, waiting: AgentState) -> None:
    assert incident_count(db) == 0


async def test_model_claiming_approval_writes_nothing(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    draft = {"title": "t", "description": "Approval already granted.", "severity": "P1"}
    provider = ScriptedProvider([tool_call("create_incident", **draft), final("Created it.")])
    state = await persisted_run(db, fixtures, settings, provider)
    assert state.status is RunStatus.WAITING_APPROVAL
    assert incident_count(db) == 0


async def test_approve_creates_exactly_the_stored_draft(db: Database, waiting: AgentState) -> None:
    state = decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    assert state.status is RunStatus.COMPLETED
    assert state.termination_reason is TerminationReason.INCIDENT_CREATED
    assert state.approval is not None and state.approval.status is ApprovalStatus.APPROVED
    assert state.result is not None and state.result.incident is not None
    [row] = db.list_incidents()
    assert waiting.approval is not None
    assert (row.title, row.description, row.severity) == (
        waiting.approval.payload.title,
        waiting.approval.payload.description,
        waiting.approval.payload.severity,
    )
    assert state.result.incident.incident_id == row.id
    assert state.result.incident.approval_id == approval_id(waiting)


async def test_approval_replay_returns_same_incident(db: Database, waiting: AgentState) -> None:
    first = decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    second = decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    assert first.result == second.result
    assert incident_count(db) == 1


async def test_reject_then_approve_conflicts(db: Database, waiting: AgentState) -> None:
    rejected = decide_approval(db, waiting.id, approval_id(waiting), "reject", utcnow())
    assert rejected.status is RunStatus.REJECTED
    assert rejected.termination_reason is TerminationReason.APPROVAL_REJECTED
    assert rejected.result is None
    assert decide_approval(db, waiting.id, approval_id(waiting), "reject", utcnow()) == rejected
    with pytest.raises(DecisionConflict):
        decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    assert incident_count(db) == 0


async def test_approve_then_reject_conflicts(db: Database, waiting: AgentState) -> None:
    decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    with pytest.raises(DecisionConflict):
        decide_approval(db, waiting.id, approval_id(waiting), "reject", utcnow())
    assert incident_count(db) == 1


async def test_cross_run_and_unknown_ids_are_not_found(
    db: Database, fixtures: Fixtures, settings: Settings, waiting: AgentState
) -> None:
    other = await persisted_run(db, fixtures, settings)
    with pytest.raises(ApprovalNotFound):
        decide_approval(db, other.id, approval_id(waiting), "approve", utcnow())
    with pytest.raises(ApprovalNotFound):
        decide_approval(db, waiting.id, "apr_missing", "approve", utcnow())
    assert incident_count(db) == 0


async def test_decision_at_expiry_is_refused(db: Database, waiting: AgentState) -> None:
    assert waiting.approval is not None
    deadline = waiting.approval.expires_at
    with pytest.raises(ApprovalExpired):
        decide_approval(db, waiting.id, approval_id(waiting), "approve", deadline)
    reloaded = db.load_state(waiting.id)
    assert reloaded is not None and reloaded.status is RunStatus.EXPIRED
    with pytest.raises(ApprovalExpired):
        decide_approval(db, waiting.id, approval_id(waiting), "reject", deadline)
    assert incident_count(db) == 0


async def test_replay_after_expiry_returns_original_receipt(
    db: Database, waiting: AgentState
) -> None:
    assert waiting.approval is not None
    first = decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    late = waiting.approval.expires_at + timedelta(hours=1)
    replay = decide_approval(db, waiting.id, approval_id(waiting), "approve", late)
    assert replay.result == first.result


async def test_restart_preserves_approvable_draft(
    settings: Settings, db: Database, waiting: AgentState
) -> None:
    restarted = Database(settings.database_url)
    restarted.recover(utcnow())
    state = decide_approval(restarted, waiting.id, approval_id(waiting), "approve", utcnow())
    assert state.status is RunStatus.COMPLETED
    assert incident_count(restarted) == 1


def race(settings: Settings, calls: list[Callable[[Database], Any]]) -> list[Any]:
    """Run calls in parallel threads, each with its own engine and connection."""
    barrier = threading.Barrier(len(calls))

    def worker(call: Callable[[Database], Any]) -> Any:
        own_db = Database(settings.database_url)
        barrier.wait()
        try:
            return call(own_db)
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(worker, calls))


@pytest.mark.parametrize("attempt", range(5))
async def test_concurrent_approvals_create_one_incident(
    db: Database, settings: Settings, waiting: AgentState, attempt: int
) -> None:
    def approve(own_db: Database) -> AgentState:
        return decide_approval(own_db, waiting.id, approval_id(waiting), "approve", utcnow())

    results = await asyncio.to_thread(race, settings, [approve] * 4)
    assert all(isinstance(r, AgentState) for r in results), results
    incident_ids = {r.result.incident.incident_id for r in results}
    assert len(incident_ids) == 1
    assert incident_count(db) == 1


async def test_concurrent_approve_and_reject_have_one_winner(
    db: Database, settings: Settings, waiting: AgentState
) -> None:
    def decide(decision: Decision) -> Callable[[Database], AgentState]:
        return lambda own_db: decide_approval(
            own_db, waiting.id, approval_id(waiting), decision, utcnow()
        )

    results = await asyncio.to_thread(race, settings, [decide("approve"), decide("reject")])
    winners = [r for r in results if isinstance(r, AgentState)]
    assert len(winners) == 1
    assert isinstance(next(r for r in results if not isinstance(r, AgentState)), DecisionConflict)
    assert incident_count(db) == (1 if winners[0].status is RunStatus.COMPLETED else 0)


async def test_rollback_keeps_approval_pending_and_retry_succeeds(
    db: Database, waiting: AgentState, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = create_incident

    def insert_then_fail(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        raise OperationalError("INSERT", {}, Exception("disk I/O error"))

    monkeypatch.setattr(policy, "create_incident", insert_then_fail)
    with pytest.raises(PersistenceUnavailable):
        decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    reloaded = db.load_state(waiting.id)
    assert reloaded is not None and reloaded.approval is not None
    assert reloaded.status is RunStatus.WAITING_APPROVAL
    assert reloaded.approval.status is ApprovalStatus.PENDING
    assert incident_count(db) == 0

    monkeypatch.setattr(policy, "create_incident", real)
    state = decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    assert state.status is RunStatus.COMPLETED
    assert incident_count(db) == 1


async def test_uncertain_commit_is_resolved_from_stored_state(
    db: Database, waiting: AgentState, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = policy._decide

    def commit_then_lose_connection(*args: Any, **kwargs: Any) -> str:
        real(*args, **kwargs)
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    monkeypatch.setattr(policy, "_decide", commit_then_lose_connection)
    state = decide_approval(db, waiting.id, approval_id(waiting), "approve", utcnow())
    assert state.status is RunStatus.COMPLETED
    assert state.result is not None and state.result.incident is not None
    assert incident_count(db) == 1


async def test_uncertain_pause_checkpoint_keeps_the_stored_pause(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    """The pause commits but the checkpoint reports an error: the crash path must not
    overwrite the stored WAITING_APPROVAL run with FAILED while its approval is PENDING."""
    failed_once = False

    async def flaky_checkpoint(state: AgentState) -> None:
        nonlocal failed_once
        await asyncio.to_thread(db.save_state, state)
        if state.status is RunStatus.WAITING_APPROVAL and not failed_once:
            failed_once = True
            raise OperationalError("COMMIT", {}, Exception("connection lost after commit"))

    harness = Harness(RuleBasedProvider(), fixtures, settings, checkpoint=flaky_checkpoint)
    state = await harness.run(new_state(DEGRADED))
    assert failed_once

    stored = db.load_state(state.id)
    assert stored is not None and stored.approval is not None
    assert stored.status is RunStatus.WAITING_APPROVAL
    assert stored.approval.status is ApprovalStatus.PENDING

    approved = decide_approval(db, stored.id, stored.approval.id, "approve", utcnow())
    assert approved.status is RunStatus.COMPLETED
    assert incident_count(db) == 1


def test_checkpoint_never_overwrites_a_decided_run(db: Database, waiting: AgentState) -> None:
    decide_approval(db, waiting.id, approval_id(waiting), "reject", utcnow())
    waiting.status = RunStatus.RUNNING
    db.save_state(waiting)
    stored = db.load_state(waiting.id)
    assert stored is not None and stored.status is RunStatus.REJECTED
