"""HTTP routes. They translate requests and errors; business rules live in app.agent."""

import asyncio
from typing import Any, cast

from fastapi import APIRouter, Request

from app.agent.harness import Harness
from app.agent.policy import (
    ApprovalExpired,
    ApprovalNotFound,
    DecisionConflict,
    DecisionError,
    PersistenceUnavailable,
    decide_approval,
)
from app.agent.state import AgentState, utcnow
from app.database import Database
from app.schemas import DecisionRequest, IncidentResponse, RunCreate, RunResponse, StepResponse

router = APIRouter()

DECISION_ERRORS: dict[type[DecisionError], tuple[int, str]] = {
    ApprovalNotFound: (404, "APPROVAL_NOT_FOUND"),
    DecisionConflict: (409, "DECISION_CONFLICT"),
    ApprovalExpired: (410, "APPROVAL_EXPIRED"),
    PersistenceUnavailable: (503, "PERSISTENCE_UNAVAILABLE"),
}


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
    state = AgentState(objective=body.objective, created_at=utcnow())
    state = await get_harness(request).run(state)
    # Respond with what was committed, which is authoritative if a checkpoint failed.
    stored = await asyncio.to_thread(get_db(request).get_run, state.id, utcnow())
    return RunResponse.model_validate(stored or state)


@router.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, request: Request) -> RunResponse:
    return RunResponse.model_validate(load_run(get_db(request), run_id))


@router.get("/api/v1/runs/{run_id}/steps")
def get_steps(run_id: str, request: Request) -> list[StepResponse]:
    return [StepResponse.model_validate(s) for s in load_run(get_db(request), run_id).steps]


@router.post("/api/v1/runs/{run_id}/approvals/{approval_id}")
def decide(run_id: str, approval_id: str, body: DecisionRequest, request: Request) -> RunResponse:
    """Operator decision; never exposed to the model. A sync route, so FastAPI runs the
    blocking transaction in a worker thread instead of on the event loop."""
    try:
        state = decide_approval(get_db(request), run_id, approval_id, body.decision, utcnow())
    except DecisionError as exc:
        status, code = DECISION_ERRORS[type(exc)]
        raise ApiError(status, code, str(exc)) from exc
    return RunResponse.model_validate(state)


@router.get("/api/v1/incidents")
def list_incidents(request: Request) -> list[IncidentResponse]:
    return [IncidentResponse.model_validate(row) for row in get_db(request).list_incidents()]
