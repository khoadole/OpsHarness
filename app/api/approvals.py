"""Operator decision route. Never exposed to the model as a tool."""

from fastapi import APIRouter, Request

from app.agent.policy import (
    ApprovalExpired,
    ApprovalNotFound,
    DecisionConflict,
    PersistenceUnavailable,
    decide_approval,
)
from app.agent.state import utcnow
from app.api.runs import ApiError, get_db, run_response
from app.schemas import DecisionRequest, RunResponse

router = APIRouter()


@router.post("/api/v1/runs/{run_id}/approvals/{approval_id}")
def decide(run_id: str, approval_id: str, body: DecisionRequest, request: Request) -> RunResponse:
    """Sync route: FastAPI runs it in a worker thread, so the blocking transaction
    never stalls the event loop."""
    try:
        state = decide_approval(get_db(request), run_id, approval_id, body.decision, utcnow())
    except ApprovalNotFound as exc:
        raise ApiError(404, "APPROVAL_NOT_FOUND", str(exc)) from exc
    except DecisionConflict as exc:
        raise ApiError(409, "DECISION_CONFLICT", str(exc)) from exc
    except ApprovalExpired as exc:
        raise ApiError(410, "APPROVAL_EXPIRED", str(exc)) from exc
    except PersistenceUnavailable as exc:
        raise ApiError(503, "PERSISTENCE_UNAVAILABLE", str(exc)) from exc
    return run_response(state)
