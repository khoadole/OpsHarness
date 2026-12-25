"""T05-T07 at the registry level: allowlist, argument and output validation."""

from typing import Any

import pytest
from pydantic import BaseModel

from app.schemas import ErrorCode, ServiceStatus, ServiceStatusInput
from app.tools.executor import (
    ApprovalRequired,
    Budget,
    Observation,
    error_code_of,
    execute_tool,
    validate_output,
)
from app.tools.registry import (
    REGISTRY,
    Fixtures,
    ToolCallError,
    ToolSpec,
    get_tool,
    validate_arguments,
)


def status_spec(handler: Any) -> ToolSpec:
    return ToolSpec(
        name="get_service_status",
        description="test double",
        input_model=ServiceStatusInput,
        output_model=ServiceStatus,
        handler=handler,
    )


async def run_tool(spec: ToolSpec, args: BaseModel, fixtures: Fixtures) -> Observation:
    return await execute_tool(spec, args, fixtures, budget=Budget(10), attempt_timeout=1, retries=0)


def test_allowlist_is_exactly_three_tools() -> None:
    assert set(REGISTRY) == {"search_knowledge_base", "get_service_status", "create_incident"}


def test_registry_is_read_only() -> None:
    with pytest.raises(TypeError):
        REGISTRY["evil"] = REGISTRY["get_service_status"]  # type: ignore[index]


def test_only_create_incident_requires_approval() -> None:
    assert {n for n, s in REGISTRY.items() if s.requires_approval} == {"create_incident"}
    assert REGISTRY["create_incident"].handler is None


@pytest.mark.parametrize("name", ["delete_database", "os.system", "__import__", "", "eval"])
def test_unknown_tools_are_rejected(name: str) -> None:
    with pytest.raises(ToolCallError) as exc:
        get_tool(name)
    assert exc.value.code == ErrorCode.UNKNOWN_TOOL


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"service_name": "pay ment"},
        {"service_name": "payment-service", "force": True},
        ["payment-service"],
        "payment-service",
        None,
    ],
)
def test_invalid_arguments_are_rejected(arguments: object) -> None:
    with pytest.raises(ToolCallError) as exc:
        validate_arguments(get_tool("get_service_status"), arguments)
    assert exc.value.code == ErrorCode.INVALID_ARGUMENTS


def test_incident_arguments_cannot_carry_approval_flags() -> None:
    draft = {"title": "t", "description": "d", "severity": "P2", "approved": True}
    with pytest.raises(ToolCallError):
        validate_arguments(get_tool("create_incident"), draft)


def test_error_message_omits_rejected_values() -> None:
    with pytest.raises(ToolCallError) as exc:
        validate_arguments(get_tool("search_knowledge_base"), {"query": "x" * 300})
    assert "xxxx" not in exc.value.message


async def test_valid_read_returns_observation(fixtures: Fixtures) -> None:
    spec = get_tool("get_service_status")
    result = await run_tool(
        spec, validate_arguments(spec, {"service_name": "auth-service"}), fixtures
    )
    assert error_code_of(result) is None
    assert result["status"] == "healthy"


async def test_permanent_tool_error_becomes_typed_observation(fixtures: Fixtures) -> None:
    spec = get_tool("get_service_status")
    args = validate_arguments(spec, {"service_name": "billing-service"})
    result = await run_tool(spec, args, fixtures)
    assert error_code_of(result) == ErrorCode.SERVICE_NOT_FOUND
    assert result["error"]["code"] == "SERVICE_NOT_FOUND"


async def test_invalid_output_is_excluded(fixtures: Fixtures) -> None:
    async def broken(_: Fixtures, args: ServiceStatusInput) -> dict[str, object]:
        return {
            "service_name": args.service_name,
            "status": "healthy",
            "error_rate": 1.5,
            "latency_ms": 1,
        }

    spec = status_spec(broken)
    result = await run_tool(spec, ServiceStatusInput(service_name="a"), fixtures)
    assert error_code_of(result) == ErrorCode.INVALID_TOOL_OUTPUT
    assert "1.5" not in str(result)


def test_output_must_echo_requested_service() -> None:
    spec = status_spec(None)
    other = ServiceStatus(service_name="b", status="healthy", error_rate=0, latency_ms=1)
    result = validate_output(spec, ServiceStatusInput(service_name="a"), other)
    assert error_code_of(result) == ErrorCode.INVALID_TOOL_OUTPUT


async def test_unexpected_handler_exception_is_contained(fixtures: Fixtures) -> None:
    async def crash(_: Fixtures, __: ServiceStatusInput) -> None:
        raise RuntimeError("secret internal detail")

    result = await run_tool(status_spec(crash), ServiceStatusInput(service_name="a"), fixtures)
    assert error_code_of(result) == ErrorCode.TOOL_ERROR
    assert "secret internal detail" not in str(result)


async def test_approval_gated_tool_cannot_be_dispatched(fixtures: Fixtures) -> None:
    spec = get_tool("create_incident")
    args = validate_arguments(spec, {"title": "t", "description": "d", "severity": "P2"})
    with pytest.raises(ApprovalRequired):
        await run_tool(spec, args, fixtures)
