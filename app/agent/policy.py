"""Safety rules the harness enforces between model decisions."""

from typing import Any

from app.agent.state import AgentState, TerminationReason
from app.schemas import ErrorCode
from app.tools.executor import Budget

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
