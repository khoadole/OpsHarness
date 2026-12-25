"""SQLite persistence with SQLAlchemy.

Every public method opens one short transaction and closes it before returning, so no
transaction is ever held across a model or tool call. Write transactions start with
BEGIN IMMEDIATE: writers queue on SQLite's single write lock (bounded by busy_timeout)
instead of failing on a lock upgrade halfway through a read-then-write transaction.
Read-only transactions use a plain BEGIN, so WAL lets them run alongside a writer.
"""

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Dialect,
    Engine,
    ForeignKey,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    create_engine,
    event,
    select,
    text,
    update,
)
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.sql.dml import Update

from app.agent.state import (
    AgentState,
    ApprovalStatus,
    ExecutionStep,
    PendingApproval,
    RunStatus,
    TerminationReason,
)
from app.schemas import IncidentDraft, RunResult

BUSY_TIMEOUT_MS = 5000
READ_ONLY = "opsharness_read_only"


class UTCDateTime(TypeDecorator[datetime]):
    """Stores naive UTC in SQLite and always returns timezone-aware UTC datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.astimezone(UTC).replace(tzinfo=None) if value is not None else None

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return value.replace(tzinfo=UTC) if value is not None else None


def _in(column: str, values: type[Any]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Base(DeclarativeBase):
    pass


class RunRow(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(_in("status", RunStatus), name="run_status"),
        CheckConstraint("step_count >= 0 AND active_ms >= 0", name="run_counters"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    objective: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    step_count: Mapped[int]
    active_ms: Mapped[int]
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    termination_reason: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime)


class StepRow(Base):
    __tablename__ = "execution_steps"
    __table_args__ = (UniqueConstraint("run_id", "ordinal", name="step_ordinal"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    ordinal: Mapped[int]
    decision_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    tool_name: Mapped[str | None] = mapped_column(String(64))
    args_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    call_id: Mapped[str | None] = mapped_column(String(128))
    observation_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(32))
    llm_attempts: Mapped[int]
    tool_attempts: Mapped[int]
    duration_ms: Mapped[int]
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


class ApprovalRow(Base):
    __tablename__ = "approvals"
    __table_args__ = (CheckConstraint(_in("status", ApprovalStatus), name="approval_status"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("agent_runs.id"), index=True)
    step_id: Mapped[str] = mapped_column(ForeignKey("execution_steps.id"), unique=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class IncidentRow(Base):
    __tablename__ = "incidents"
    __table_args__ = (CheckConstraint("severity IN ('P1', 'P2', 'P3', 'P4')", name="severity"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    approval_id: Mapped[str] = mapped_column(ForeignKey("approvals.id"), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(2))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime)


def _configure_sqlite(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def on_connect(dbapi_connection: Any, _: Any) -> None:
        dbapi_connection.isolation_level = None  # SQLAlchemy emits BEGIN itself
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        cursor.close()

    @event.listens_for(engine, "begin")
    def on_begin(connection: Any) -> None:
        read_only = connection.get_execution_options().get(READ_ONLY, False)
        connection.exec_driver_sql("BEGIN" if read_only else "BEGIN IMMEDIATE")


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_engine(url)
        if self.engine.dialect.name == "sqlite":
            _configure_sqlite(self.engine)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.readers = sessionmaker(
            self.engine.execution_options(**{READ_ONLY: True}), expire_on_commit=False
        )

    def create_schema(self) -> None:
        Base.metadata.create_all(self.engine)

    def ping(self) -> None:
        with self.readers.begin() as session:
            session.execute(text("SELECT 1"))

    def save_state(self, state: AgentState) -> bool:
        """Checkpoint a run that is still RUNNING in the database (or not yet stored).

        Once a run is paused or terminal, the stored row is authoritative: a late or
        retried checkpoint returns False instead of overwriting it. The approval row is
        inserted once and never changed here.
        """
        with self.sessions.begin() as session:
            stored = session.get(RunRow, state.id)
            if stored is not None and stored.status != RunStatus.RUNNING:
                return False
            session.merge(_run_row(state))
            for step in state.steps:
                session.merge(_step_row(state.id, step))
            approval = state.approval
            if approval is not None and session.get(ApprovalRow, approval.id) is None:
                session.flush()
                session.add(_approval_row(state.id, approval))
        return True

    def load_state(self, run_id: str) -> AgentState | None:
        with self.readers.begin() as session:
            return _load(session, run_id)

    def get_run(self, run_id: str, now: datetime) -> AgentState | None:
        """Load a run after applying any overdue approval expiry."""
        with self.sessions.begin() as session:
            _expire_overdue(session, now, run_id)
            return _load(session, run_id)

    def list_incidents(self) -> list[IncidentRow]:
        with self.readers.begin() as session:
            return list(session.scalars(select(IncidentRow).order_by(IncidentRow.created_at)))

    def recover(self, now: datetime) -> tuple[int, int]:
        """Startup recovery for a single worker: (interrupted runs, expired approvals)."""
        with self.sessions.begin() as session:
            interrupted = execute_update(
                session,
                update(RunRow)
                .where(RunRow.status == RunStatus.RUNNING)
                .values(
                    status=RunStatus.FAILED,
                    termination_reason=TerminationReason.INTERRUPTED,
                    updated_at=now,
                ),
            )
            expired = _expire_overdue(session, now)
        return interrupted, expired


def execute_update(session: Session, statement: Update) -> int:
    """Execute an UPDATE and return the number of affected rows."""
    result = cast(CursorResult[Any], session.execute(statement))
    return result.rowcount


def _expire_overdue(session: Session, now: datetime, run_id: str | None = None) -> int:
    query = select(ApprovalRow).where(
        ApprovalRow.status == ApprovalStatus.PENDING, ApprovalRow.expires_at <= now
    )
    if run_id is not None:
        query = query.where(ApprovalRow.run_id == run_id)
    approvals = list(session.scalars(query))
    for approval in approvals:
        expire_approval(session, approval, now)
    return len(approvals)


def expire_approval(session: Session, approval: ApprovalRow, now: datetime) -> None:
    approval.status = ApprovalStatus.EXPIRED
    approval.decided_at = now
    session.execute(
        update(RunRow)
        .where(RunRow.id == approval.run_id, RunRow.status == RunStatus.WAITING_APPROVAL)
        .values(
            status=RunStatus.EXPIRED,
            termination_reason=TerminationReason.APPROVAL_EXPIRED,
            updated_at=now,
        )
    )


def _load(session: Session, run_id: str) -> AgentState | None:
    run = session.get(RunRow, run_id)
    if run is None:
        return None
    steps = session.scalars(
        select(StepRow).where(StepRow.run_id == run_id).order_by(StepRow.ordinal)
    )
    approval = session.scalars(select(ApprovalRow).where(ApprovalRow.run_id == run_id)).first()
    return AgentState(
        id=run.id,
        objective=run.objective,
        status=RunStatus(run.status),
        termination_reason=(
            TerminationReason(run.termination_reason) if run.termination_reason else None
        ),
        active_ms=run.active_ms,
        steps=[_step_from_row(row) for row in steps],
        approval=_approval_from_row(approval) if approval else None,
        result=RunResult.model_validate(run.result_json) if run.result_json else None,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _run_row(state: AgentState) -> RunRow:
    return RunRow(
        id=state.id,
        objective=state.objective,
        status=state.status,
        step_count=state.step_count,
        active_ms=state.active_ms,
        result_json=state.result.model_dump(mode="json") if state.result else None,
        termination_reason=state.termination_reason,
        created_at=state.created_at,
        updated_at=state.updated_at,
    )


def _step_row(run_id: str, step: ExecutionStep) -> StepRow:
    return StepRow(
        id=step.id,
        run_id=run_id,
        ordinal=step.ordinal,
        decision_json=step.decision,
        tool_name=step.tool_name,
        args_json=step.arguments,
        call_id=step.call_id,
        observation_json=step.observation,
        error_code=step.error_code,
        llm_attempts=step.llm_attempts,
        tool_attempts=step.tool_attempts,
        duration_ms=step.duration_ms,
        input_tokens=step.input_tokens,
        output_tokens=step.output_tokens,
        created_at=step.created_at,
    )


def _step_from_row(row: StepRow) -> ExecutionStep:
    return ExecutionStep(
        id=row.id,
        ordinal=row.ordinal,
        created_at=row.created_at,
        decision=row.decision_json,
        tool_name=row.tool_name,
        arguments=row.args_json,
        call_id=row.call_id,
        observation=row.observation_json,
        error_code=row.error_code,
        llm_attempts=row.llm_attempts,
        tool_attempts=row.tool_attempts,
        duration_ms=row.duration_ms,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
    )


def _approval_row(run_id: str, approval: PendingApproval) -> ApprovalRow:
    return ApprovalRow(
        id=approval.id,
        run_id=run_id,
        step_id=approval.step_id,
        payload_json=approval.payload.model_dump(mode="json"),
        status=approval.status,
        created_at=approval.created_at,
        expires_at=approval.expires_at,
        decided_at=approval.decided_at,
    )


def _approval_from_row(row: ApprovalRow) -> PendingApproval:
    return PendingApproval(
        id=row.id,
        step_id=row.step_id,
        payload=IncidentDraft.model_validate(row.payload_json),
        status=ApprovalStatus(row.status),
        created_at=row.created_at,
        expires_at=row.expires_at,
        decided_at=row.decided_at,
    )
