"""Run, step, incident and health routes. Business rules live in app.agent."""

import asyncio
from typing import Any, cast

from fastapi import APIRouter, Request

from app.agent.harness import Harness
from app.agent.state import AgentState, utcnow
from app.database import Database
from app.schemas import (
    ApprovalView,
    IncidentResponse,
    RunCreate,
    RunResponse,
    StepResponse,
)

router = APIRouter()


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def get_db(request: Request) -> Database:
    return cast(Database, request.app.state.db)


def get_harness(request: Request) -> Harness:
    return cast(Harness, request.app.state.harness)


def run_response(state: AgentState) -> RunResponse:
    approval = state.approval
    return RunResponse(
        id=state.id,
        objective=state.objective,
        status=state.status,
        termination_reason=state.termination_reason,
        step_count=state.step_count,
        active_ms=state.active_ms,
        approval=(
            ApprovalView(
                id=approval.id,
                status=approval.status,
                payload=approval.payload,
                expires_at=approval.expires_at,
                decided_at=approval.decided_at,
            )
            if approval
            else None
        ),
        result=state.result,
        created_at=state.created_at,
        updated_at=state.updated_at or state.created_at,
    )


def load_run(db: Database, run_id: str) -> AgentState:
    state = db.get_run(run_id, utcnow())
    if state is None:
        raise ApiError(404, "RUN_NOT_FOUND", f"No run with id {run_id[:64]}.")
    return state


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    try:
        get_db(request).ping()
    except Exception as exc:
        raise ApiError(503, "PERSISTENCE_UNAVAILABLE", "Database is unavailable.") from exc
    return {"status": "ok", "provider": get_harness(request).provider.name}


@router.post("/api/v1/runs", status_code=201)
async def create_run(body: RunCreate, request: Request) -> RunResponse:
    state = await get_harness(request).run(
        AgentState(objective=body.objective, created_at=utcnow())
    )
    # Respond with what was committed, which is authoritative if a checkpoint failed.
    stored = await asyncio.to_thread(get_db(request).get_run, state.id, utcnow())
    return run_response(stored or state)


@router.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, request: Request) -> RunResponse:
    return run_response(load_run(get_db(request), run_id))


@router.get("/api/v1/runs/{run_id}/steps")
def get_steps(run_id: str, request: Request) -> list[StepResponse]:
    state = load_run(get_db(request), run_id)
    return [
        StepResponse(
            ordinal=s.ordinal,
            decision=s.decision,
            tool_name=s.tool_name,
            arguments=s.arguments,
            observation=s.observation,
            error_code=s.error_code,
            llm_attempts=s.llm_attempts,
            tool_attempts=s.tool_attempts,
            duration_ms=s.duration_ms,
            input_tokens=s.input_tokens,
            output_tokens=s.output_tokens,
            created_at=s.created_at,
        )
        for s in state.steps
    ]


@router.get("/api/v1/incidents")
def list_incidents(request: Request) -> list[IncidentResponse]:
    return [
        IncidentResponse.model_validate(
            {
                "incident_id": row.id,
                "approval_id": row.approval_id,
                "title": row.title,
                "description": row.description,
                "severity": row.severity,
                "created_at": row.created_at,
            }
        )
        for row in get_db(request).list_incidents()
    ]
