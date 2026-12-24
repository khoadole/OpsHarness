"""Dispatches validated read calls and validates their results."""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from app.schemas import ErrorCode
from app.tools.implementations import Fixtures, ToolError
from app.tools.registry import ToolSpec, describe_validation_error

Observation = dict[str, Any]


class ApprovalRequired(Exception):
    """Raised if anything tries to dispatch an approval-gated tool directly."""


@dataclass(frozen=True)
class ToolResult:
    observation: Observation
    error_code: str | None = None
    attempts: int = 1


def error_observation(code: str, message: str) -> Observation:
    return {"error": {"code": str(code), "message": message}}


async def execute_tool(spec: ToolSpec, args: BaseModel, fixtures: Fixtures) -> ToolResult:
    if spec.handler is None:
        raise ApprovalRequired(spec.name)
    try:
        output = await spec.handler(fixtures, args)
    except ToolError as exc:
        return ToolResult(error_observation(exc.code, exc.message), exc.code)
    except Exception:
        return ToolResult(
            error_observation(ErrorCode.TOOL_ERROR, f"{spec.name} failed unexpectedly."),
            ErrorCode.TOOL_ERROR,
        )
    return validate_output(spec, args, output)


def validate_output(spec: ToolSpec, args: BaseModel, output: object) -> ToolResult:
    """Validate against the output schema; fields echoed from the input must match it."""
    raw = output.model_dump(mode="json") if isinstance(output, BaseModel) else output
    try:
        observation = spec.output_model.model_validate(raw).model_dump(mode="json")
    except ValidationError as exc:
        return _invalid_output(spec, describe_validation_error(exc))
    for key, expected in args.model_dump(mode="json").items():
        if key in observation and observation[key] != expected:
            return _invalid_output(spec, f"{key} does not match the request")
    return ToolResult(observation)


def _invalid_output(spec: ToolSpec, detail: str) -> ToolResult:
    message = f"{spec.name} returned invalid output ({detail})."
    return ToolResult(
        error_observation(ErrorCode.INVALID_TOOL_OUTPUT, message), ErrorCode.INVALID_TOOL_OUTPUT
    )
