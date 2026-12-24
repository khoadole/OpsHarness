"""Explicit allowlist of the tools the model may name, with their contracts."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ValidationError

from app.schemas import (
    ErrorCode,
    IncidentDraft,
    IncidentReceipt,
    SearchInput,
    SearchOutput,
    ServiceStatus,
    ServiceStatusInput,
)
from app.tools.implementations import Fixtures, get_service_status, search_knowledge_base

Handler = Callable[[Fixtures, Any], Awaitable[object]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Handler | None
    """None means the model may only propose the call; it is never dispatched."""

    @property
    def requires_approval(self) -> bool:
        return self.handler is None


class ToolCallError(Exception):
    """The model named an unknown tool or supplied invalid arguments."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


REGISTRY: Mapping[str, ToolSpec] = MappingProxyType(
    {
        spec.name: spec
        for spec in (
            ToolSpec(
                name="search_knowledge_base",
                description="Keyword search over operational runbooks. Returns up to five hits.",
                input_model=SearchInput,
                output_model=SearchOutput,
                handler=search_knowledge_base,
            ),
            ToolSpec(
                name="get_service_status",
                description="Current health, error rate and latency of one service.",
                input_model=ServiceStatusInput,
                output_model=ServiceStatus,
                handler=get_service_status,
            ),
            ToolSpec(
                name="create_incident",
                description=(
                    "Propose an incident. Nothing is created until a human operator "
                    "approves the exact draft."
                ),
                input_model=IncidentDraft,
                output_model=IncidentReceipt,
                handler=None,
            ),
        )
    }
)


def get_tool(name: str) -> ToolSpec:
    spec = REGISTRY.get(name)
    if spec is None:
        raise ToolCallError(ErrorCode.UNKNOWN_TOOL, f"Unknown tool {name[:64]!r}.")
    return spec


def validate_arguments(spec: ToolSpec, arguments: object) -> BaseModel:
    try:
        return spec.input_model.model_validate(arguments)
    except ValidationError as exc:
        raise ToolCallError(ErrorCode.INVALID_ARGUMENTS, describe_validation_error(exc)) from exc


def describe_validation_error(exc: ValidationError, limit: int = 300) -> str:
    """A short, model-safe summary that omits the rejected input values."""
    parts = [f"{'.'.join(map(str, e['loc'])) or 'value'}: {e['msg']}" for e in exc.errors()]
    return "; ".join(parts)[:limit]
