"""Persistence, constraints, restart recovery and expiry (T08, T09, T28, T29)."""

import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.agent.harness import Harness
from app.agent.state import AgentState, ApprovalStatus, RunStatus, TerminationReason, utcnow
from app.config import Settings
from app.database import Database, IncidentRow, StepRow
from app.llm.mock import RuleBasedProvider
from app.tools.implementations import Fixtures
from tests.conftest import new_state

DEGRADED = "Check payment-service and open an incident if it is unhealthy."


async def run_persisted(
    db: Database, fixtures: Fixtures, settings: Settings, objective: str
) -> AgentState:
    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    harness = Harness(RuleBasedProvider(), fixtures, settings, checkpoint=checkpoint)
    return await harness.run(new_state(objective))


def test_sqlite_pragmas_are_enabled(db: Database) -> None:
    with db.engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"


async def test_completed_run_survives_reload(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    state = await run_persisted(db, fixtures, settings, "Check inventory-service.")
    reloaded = Database(settings.database_url).load_state(state.id)
    assert reloaded is not None
    assert reloaded.status is RunStatus.COMPLETED
    assert [s.ordinal for s in reloaded.steps] == [1, 2]
    assert reloaded.steps[0].observation == state.steps[0].observation
    assert reloaded.result == state.result
    assert reloaded.created_at.tzinfo is not None
    assert reloaded.active_ms == state.active_ms


async def test_pending_approval_survives_restart(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    state = await run_persisted(db, fixtures, settings, DEGRADED)
    assert state.approval is not None
    restarted = Database(settings.database_url)
    assert restarted.recover(utcnow()) == (0, 0)
    reloaded = restarted.load_state(state.id)
    assert reloaded is not None and reloaded.approval is not None
    assert reloaded.status is RunStatus.WAITING_APPROVAL
    assert reloaded.approval.payload == state.approval.payload
    assert reloaded.approval.status is ApprovalStatus.PENDING


def test_startup_marks_interrupted_runs_failed(db: Database) -> None:
    state = new_state()
    state.add_step(utcnow())
    db.save_state(state)
    assert db.recover(utcnow()) == (1, 0)
    reloaded = db.load_state(state.id)
    assert reloaded is not None
    assert reloaded.status is RunStatus.FAILED
    assert reloaded.termination_reason is TerminationReason.INTERRUPTED


async def test_startup_expires_overdue_approvals(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    state = await run_persisted(db, fixtures, settings, DEGRADED)
    later = utcnow() + timedelta(seconds=settings.approval_ttl_seconds + 1)
    assert db.recover(later) == (0, 1)
    reloaded = db.load_state(state.id)
    assert reloaded is not None and reloaded.approval is not None
    assert reloaded.status is RunStatus.EXPIRED
    assert reloaded.termination_reason is TerminationReason.APPROVAL_EXPIRED
    assert reloaded.approval.status is ApprovalStatus.EXPIRED


async def test_read_applies_expiry_lazily(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    state = await run_persisted(db, fixtures, settings, DEGRADED)
    assert state.approval is not None
    on_time = db.get_run(state.id, state.approval.expires_at - timedelta(seconds=1))
    assert on_time is not None and on_time.status is RunStatus.WAITING_APPROVAL
    late = db.get_run(state.id, state.approval.expires_at)
    assert late is not None and late.status is RunStatus.EXPIRED


def test_missing_run_returns_none(db: Database) -> None:
    assert db.get_run("run_missing", utcnow()) is None


def test_step_ordinals_are_unique_per_run(db: Database) -> None:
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


def test_foreign_keys_are_enforced(db: Database) -> None:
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


async def test_limit_terminations_are_persisted(
    db: Database, fixtures: Fixtures, settings: Settings
) -> None:
    from app.llm.mock import ScriptedProvider, tool_call

    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    two_steps = settings.model_copy(update={"max_agent_steps": 2})
    script = [
        tool_call("get_service_status", service_name=n) for n in ("auth-service", "x-service")
    ]
    harness = Harness(ScriptedProvider(script), fixtures, two_steps, checkpoint=checkpoint)
    state = await harness.run(new_state())
    stored = db.load_state(state.id)
    assert stored is not None
    assert stored.status is RunStatus.LIMIT_EXCEEDED
    assert stored.termination_reason is TerminationReason.STEP_LIMIT
    assert stored.active_ms == state.active_ms

    timed_out = new_state()
    timed_out.active_ms = int(settings.max_execution_seconds * 1000)
    harness = Harness(ScriptedProvider([]), fixtures, settings, checkpoint=checkpoint)
    await harness.run(timed_out)
    stored = db.load_state(timed_out.id)
    assert stored is not None and stored.termination_reason is TerminationReason.TIME_LIMIT


def test_reads_do_not_wait_for_a_writer(db: Database, settings: Settings) -> None:
    import sqlite3
    import time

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
