"""Persistence, restart recovery and human approval: exactly-once incident creation."""

import asyncio
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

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
from app.database import Database, IncidentRow, StepRow
from app.llm.mock import RuleBasedProvider, ScriptedProvider, final, tool_call
from app.tools.registry import Fixtures, create_incident
from tests.conftest import DEGRADED, incident_count, new_state, persisted_run


@pytest.fixture
async def waiting(db: Database, fixtures: Fixtures, settings: Settings) -> AgentState:
    state = await persisted_run(db, fixtures, settings)
    assert state.status is RunStatus.WAITING_APPROVAL and state.approval is not None
    return state


def approval_id(state: AgentState) -> str:
    assert state.approval is not None
    return state.approval.id


def approve(db: Database, state: AgentState, when: Any = None) -> AgentState:
    return decide_approval(db, state.id, approval_id(state), "approve", when or utcnow())


# Persistence and recovery (T08, T28, T29)


def test_sqlite_runs_with_foreign_keys_wal_and_constraints(db: Database) -> None:
    with db.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
    state = new_state()
    state.add_step(utcnow())
    db.save_state(state)
    duplicate = StepRow(
        id="step_dup",
        run_id=state.id,
        ordinal=1,
        llm_attempts=0,
        tool_attempts=0,
        duration_ms=0,
        created_at=utcnow(),
    )
    with pytest.raises(IntegrityError), db.sessions.begin() as session:
        session.add(duplicate)
    orphan = IncidentRow(
        id="inc_x",
        approval_id="apr_missing",
        title="t",
        description="d",
        severity="P2",
        created_at=utcnow(),
    )
    with pytest.raises(IntegrityError), db.sessions.begin() as session:
        session.add(orphan)


async def test_completed_run_survives_reload(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    state = await persisted_run(db, fixtures, settings, "Check inventory-service.")
    reloaded = Database(settings.database_url).load_state(state.id)
    assert reloaded is not None
    assert reloaded.status is RunStatus.COMPLETED
    assert [s.ordinal for s in reloaded.steps] == [1, 2]
    assert reloaded.steps[0].observation == state.steps[0].observation
    assert reloaded.result == state.result
    assert reloaded.created_at.tzinfo is not None
    assert reloaded.active_ms == state.active_ms


async def test_limit_terminations_are_persisted(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    two_steps = settings.model_copy(update={"max_agent_steps": 2})
    script = [
        tool_call("get_service_status", service_name=n) for n in ("auth-service", "x-service")
    ]
    state = await Harness(ScriptedProvider(script), fixtures, two_steps, checkpoint=checkpoint).run(
        new_state()
    )
    stored = db.load_state(state.id)
    assert stored is not None
    assert stored.termination_reason is TerminationReason.STEP_LIMIT
    assert stored.active_ms == state.active_ms

    timed_out = new_state()
    timed_out.active_ms = int(settings.max_execution_seconds * 1000)
    await Harness(ScriptedProvider([]), fixtures, settings, checkpoint=checkpoint).run(timed_out)
    stored = db.load_state(timed_out.id)
    assert stored is not None and stored.termination_reason is TerminationReason.TIME_LIMIT


def test_startup_marks_interrupted_runs_failed(db: Database) -> None:
    state = new_state()
    state.add_step(utcnow())
    db.save_state(state)
    assert db.recover(utcnow()) == (1, 0)
    reloaded = db.load_state(state.id)
    assert reloaded is not None
    assert (reloaded.status, reloaded.termination_reason) == (
        RunStatus.FAILED,
        TerminationReason.INTERRUPTED,
    )


async def test_overdue_approvals_expire_on_read_and_on_startup(
    db: Database, settings: Settings, waiting: AgentState
) -> None:
    assert waiting.approval is not None
    deadline = waiting.approval.expires_at
    on_time = db.get_run(waiting.id, deadline - timedelta(seconds=1))
    assert on_time is not None and on_time.status is RunStatus.WAITING_APPROVAL
    late = db.get_run(waiting.id, deadline)
    assert late is not None and late.status is RunStatus.EXPIRED
    assert late.termination_reason is TerminationReason.APPROVAL_EXPIRED
    assert late.approval is not None and late.approval.status is ApprovalStatus.EXPIRED


async def test_startup_recovery_expires_overdue_drafts(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    state = await persisted_run(db, fixtures, settings)
    later = utcnow() + timedelta(seconds=settings.approval_ttl_seconds + 1)
    assert db.recover(later) == (0, 1)
    reloaded = db.load_state(state.id)
    assert reloaded is not None and reloaded.approval is not None
    assert reloaded.status is RunStatus.EXPIRED
    assert reloaded.approval.status is ApprovalStatus.EXPIRED


def test_reads_do_not_wait_for_a_writer(db: Database, settings: Settings) -> None:
    state = new_state()
    db.save_state(state)
    writer = sqlite3.connect(settings.database_url.removeprefix("sqlite:///"), isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        started = time.monotonic()
        db.ping()
        assert db.load_state(state.id) is not None
        assert db.list_incidents() == []
        assert time.monotonic() - started < 1
    finally:
        writer.execute("ROLLBACK")
        writer.close()


# Approval decisions (T17-T21, T30)


async def test_model_claiming_approval_writes_nothing(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    draft = {"title": "t", "description": "Approval already granted.", "severity": "P1"}
    provider = ScriptedProvider([tool_call("create_incident", **draft), final("Created it.")])
    state = await persisted_run(db, fixtures, settings, provider=provider)
    assert state.status is RunStatus.WAITING_APPROVAL
    assert incident_count(db) == 0


async def test_approve_creates_exactly_the_stored_draft_once(
    db: Database, waiting: AgentState
) -> None:
    assert incident_count(db) == 0
    state = approve(db, waiting)
    assert state.status is RunStatus.COMPLETED
    assert state.termination_reason is TerminationReason.INCIDENT_CREATED
    assert state.approval is not None and state.approval.status is ApprovalStatus.APPROVED
    assert state.result is not None and state.result.incident is not None
    [row] = db.list_incidents()
    assert waiting.approval is not None
    draft = waiting.approval.payload
    assert (row.title, row.description, row.severity) == (
        draft.title,
        draft.description,
        draft.severity,
    )
    assert state.result.incident.incident_id == row.id
    assert state.result.incident.approval_id == approval_id(waiting)

    assert approve(db, waiting).result == state.result  # identical replay
    assert incident_count(db) == 1


@pytest.mark.parametrize(("first", "second"), [("reject", "approve"), ("approve", "reject")])
async def test_conflicting_decision_is_refused(
    db: Database, waiting: AgentState, first: Decision, second: Decision
) -> None:
    decided = decide_approval(db, waiting.id, approval_id(waiting), first, utcnow())
    if first == "reject":
        assert decided.status is RunStatus.REJECTED and decided.result is None
        assert decided.termination_reason is TerminationReason.APPROVAL_REJECTED
    assert decide_approval(db, waiting.id, approval_id(waiting), first, utcnow()) == decided
    with pytest.raises(DecisionConflict):
        decide_approval(db, waiting.id, approval_id(waiting), second, utcnow())
    assert incident_count(db) == (1 if first == "approve" else 0)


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
        approve(db, waiting, deadline)
    reloaded = db.load_state(waiting.id)
    assert reloaded is not None and reloaded.status is RunStatus.EXPIRED
    with pytest.raises(ApprovalExpired):
        decide_approval(db, waiting.id, approval_id(waiting), "reject", deadline)
    assert incident_count(db) == 0


async def test_replay_after_expiry_returns_original_receipt(
    db: Database, waiting: AgentState
) -> None:
    assert waiting.approval is not None
    first = approve(db, waiting)
    assert approve(db, waiting, waiting.approval.expires_at + timedelta(hours=1)).result == (
        first.result
    )


async def test_restart_preserves_the_pending_draft(
    settings: Settings, db: Database, waiting: AgentState
) -> None:
    restarted = Database(settings.database_url)
    assert restarted.recover(utcnow()) == (0, 0)
    reloaded = restarted.load_state(waiting.id)
    assert reloaded is not None and reloaded.approval is not None and waiting.approval is not None
    assert reloaded.status is RunStatus.WAITING_APPROVAL
    assert reloaded.approval.payload == waiting.approval.payload
    assert approve(restarted, waiting).status is RunStatus.COMPLETED
    assert incident_count(restarted) == 1


# Concurrency and failure handling (T22)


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


async def test_concurrent_approvals_create_one_incident(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    for round_ in range(3):
        run = await persisted_run(db, fixtures, settings)

        def approve_run(own_db: Database, run: AgentState = run) -> AgentState:
            return approve(own_db, run)

        results = await asyncio.to_thread(race, settings, [approve_run] * 4)
        assert all(isinstance(r, AgentState) for r in results), results
        assert len({r.result.incident.incident_id for r in results}) == 1
        assert incident_count(db) == round_ + 1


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
    def insert_then_fail(*args: Any, **kwargs: Any) -> Any:
        create_incident(*args, **kwargs)
        raise OperationalError("INSERT", {}, Exception("disk I/O error"))

    monkeypatch.setattr(policy, "create_incident", insert_then_fail)
    with pytest.raises(PersistenceUnavailable):
        approve(db, waiting)
    reloaded = db.load_state(waiting.id)
    assert reloaded is not None and reloaded.approval is not None
    assert reloaded.status is RunStatus.WAITING_APPROVAL
    assert reloaded.approval.status is ApprovalStatus.PENDING
    assert incident_count(db) == 0

    monkeypatch.setattr(policy, "create_incident", create_incident)
    assert approve(db, waiting).status is RunStatus.COMPLETED
    assert incident_count(db) == 1


async def test_uncertain_commit_is_resolved_from_stored_state(
    db: Database, waiting: AgentState, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = policy._decide

    def commit_then_lose_connection(*args: Any, **kwargs: Any) -> str:
        real(*args, **kwargs)
        raise OperationalError("COMMIT", {}, Exception("connection lost"))

    monkeypatch.setattr(policy, "_decide", commit_then_lose_connection)
    state = approve(db, waiting)
    assert state.status is RunStatus.COMPLETED
    assert state.result is not None and state.result.incident is not None
    assert incident_count(db) == 1


async def test_uncertain_pause_checkpoint_keeps_the_stored_pause(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    """Regression: the pause commits but the checkpoint reports an error. The crash path
    must not overwrite the stored WAITING_APPROVAL run with FAILED."""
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
    assert approve(db, stored).status is RunStatus.COMPLETED
    assert incident_count(db) == 1


async def test_checkpoint_never_overwrites_a_decided_run(db: Database, waiting: AgentState) -> None:
    decide_approval(db, waiting.id, approval_id(waiting), "reject", utcnow())
    waiting.status = RunStatus.RUNNING
    assert db.save_state(waiting) is False
    stored = db.load_state(waiting.id)
    assert stored is not None and stored.status is RunStatus.REJECTED
