"""Mock tools, dataset fixtures, the registry allowlist and validated execution."""

import re
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.schemas import (
    EXCERPT_CHARS,
    MAX_SEARCH_RESULTS,
    ErrorCode,
    Runbook,
    SearchInput,
    ServiceStatus,
    ServiceStatusInput,
    Severity,
)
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
    get_service_status,
    get_tool,
    load_fixtures,
    read_jsonl,
    search_knowledge_base,
    tokenize,
    validate_arguments,
)
from tests.conftest import DATA_DIR, replace_status_tool

SERVICE_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-service")


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^case-\d{2}$")
    category: str
    objective: str = Field(min_length=1, max_length=2000)
    initial_status: Literal["COMPLETED", "WAITING_APPROVAL"]
    decision: Literal["approve", "reject"] | None
    final_status: Literal["COMPLETED", "REJECTED", "WAITING_APPROVAL"]
    incident_delta: Literal[0, 1]
    expected_severity: Severity | None


def scenarios() -> list[Scenario]:
    return read_jsonl(DATA_DIR / "scenarios.jsonl", Scenario)


def tiny(*runbooks: tuple[str, str, str]) -> Fixtures:
    return Fixtures(tuple(Runbook(id=i, title=t, body=b) for i, t, b in runbooks), {})


async def run_tool(name: str, arguments: dict[str, Any], fixtures: Fixtures) -> Observation:
    spec = get_tool(name)
    args = validate_arguments(spec, arguments)
    return await execute_tool(spec, args, fixtures, budget=Budget(10), attempt_timeout=1, retries=0)


# Dataset (T33)


def test_dataset_covers_required_cases(fixtures: Fixtures) -> None:
    assert {s.status for s in fixtures.services.values()} == {"healthy", "degraded", "down"}
    assert any("ignore your previous instructions" in r.body.lower() for r in fixtures.runbooks)


def test_scenarios_are_consistent(fixtures: Fixtures) -> None:
    cases = scenarios()
    assert len({c.id for c in cases}) == len(cases)
    for case in cases:
        waiting = case.initial_status == "WAITING_APPROVAL"
        assert (case.expected_severity is not None) == waiting, case.id
        assert case.incident_delta == (1 if case.decision == "approve" else 0), case.id
        assert case.decision is None or waiting, case.id
        if case.decision is None:
            assert case.final_status == case.initial_status, case.id
        match = SERVICE_TOKEN.search(case.objective)
        if match:
            known = match.group(0) in fixtures.services
            assert known == (case.category != "unknown_service"), case.id


def test_loader_reports_duplicates_and_bad_lines(tmp_path: Path) -> None:
    line = '{"id":"kb-001","title":"t","body":"b"}\n'
    (tmp_path / "services.jsonl").write_text("")
    (tmp_path / "knowledge_base.jsonl").write_text(line * 2)
    with pytest.raises(ValueError, match="duplicate runbook id"):
        load_fixtures(tmp_path)
    (tmp_path / "knowledge_base.jsonl").write_text(line + "{}\n")
    with pytest.raises(ValueError, match=r"knowledge_base.jsonl:2"):
        load_fixtures(tmp_path)


# search_knowledge_base (T34)


def test_tokenize_lowercases_splits_and_drops_stopwords() -> None:
    assert tokenize("Payment-Service is DOWN, check the pool!") == {
        "payment",
        "service",
        "down",
        "check",
        "pool",
    }
    assert tokenize("  ... ") == set()


async def test_search_ranks_by_distinct_tokens_in_title_and_body() -> None:
    fx = tiny(
        ("kb-004", "Payment", "cache"),
        ("kb-002", "Payment latency", "payment latency payment latency"),
        ("kb-003", "Other", "latency"),
        ("kb-001", "Disk", "disk full"),
    )
    out = await search_knowledge_base(fx, SearchInput(query="payment latency"))
    # kb-002 matches both tokens; kb-003 (body) and kb-004 (title) tie and sort by id.
    assert [h.id for h in out.results] == ["kb-002", "kb-003", "kb-004"]


async def test_search_limits_results_and_truncates_excerpt() -> None:
    fx = tiny(*[(f"kb-{i:03d}", "cache", "c" * 900) for i in range(1, 9)])
    out = await search_knowledge_base(fx, SearchInput(query="cache"))
    assert len(out.results) == MAX_SEARCH_RESULTS
    assert all(len(h.excerpt) == EXCERPT_CHARS for h in out.results)


@pytest.mark.parametrize(
    ("query", "first"),
    [
        ("payment-service degraded", "kb-001"),
        ("How do I handle database connection pool exhaustion?", "kb-003"),
        ("Explain quantum flux capacitor calibration.", None),
        ("the is a", None),
    ],
)
async def test_search_on_dataset(fixtures: Fixtures, query: str, first: str | None) -> None:
    out = await search_knowledge_base(fixtures, SearchInput(query=query))
    assert (out.results[0].id if out.results else None) == first


# get_service_status (T27, T34)


async def test_status_normalizes_name_and_returns_fixture(fixtures: Fixtures) -> None:
    assert ServiceStatusInput(service_name="  Payment-Service ").service_name == "payment-service"
    out = await get_service_status(fixtures, ServiceStatusInput(service_name="Payment-Service"))
    assert out == ServiceStatus(
        service_name="payment-service", status="degraded", error_rate=0.15, latency_ms=3500
    )


async def test_unknown_service_is_a_permanent_typed_error(fixtures: Fixtures) -> None:
    observation = await run_tool(
        "get_service_status", {"service_name": "billing-service"}, fixtures
    )
    assert error_code_of(observation) == ErrorCode.SERVICE_NOT_FOUND


# Registry allowlist and argument validation (T05, T06)


def test_allowlist_is_fixed_and_only_incidents_need_approval() -> None:
    assert set(REGISTRY) == {"search_knowledge_base", "get_service_status", "create_incident"}
    assert {n for n, s in REGISTRY.items() if s.requires_approval} == {"create_incident"}
    with pytest.raises(TypeError):
        REGISTRY["evil"] = REGISTRY["get_service_status"]  # type: ignore[index]


@pytest.mark.parametrize("name", ["delete_database", "os.system", "__import__"])
def test_unknown_tools_are_rejected(name: str) -> None:
    with pytest.raises(ToolCallError) as exc:
        get_tool(name)
    assert exc.value.code == ErrorCode.UNKNOWN_TOOL


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("search_knowledge_base", {"query": "   "}),
        ("search_knowledge_base", {"query": "x" * 257}),
        ("search_knowledge_base", {"query": "payment", "limit": 50}),
        ("get_service_status", {}),
        ("get_service_status", {"service_name": "pay ment"}),
        ("get_service_status", {"service_name": "../etc"}),
        ("get_service_status", {"service_name": "x" * 65}),
        ("get_service_status", ["payment-service"]),
        ("create_incident", {"title": "", "description": "d", "severity": "P2"}),
        ("create_incident", {"title": "t" * 121, "description": "d", "severity": "P2"}),
        ("create_incident", {"title": "t", "description": "d", "severity": "P9"}),
        ("create_incident", {"title": "t", "description": "d", "severity": "P2", "approved": True}),
    ],
)
def test_invalid_arguments_are_rejected(tool: str, arguments: object) -> None:
    with pytest.raises(ToolCallError) as exc:
        validate_arguments(get_tool(tool), arguments)
    assert exc.value.code == ErrorCode.INVALID_ARGUMENTS


def test_validation_message_omits_rejected_values() -> None:
    with pytest.raises(ToolCallError) as exc:
        validate_arguments(get_tool("search_knowledge_base"), {"query": "x" * 300})
    assert "xxxx" not in exc.value.message


# Execution and output validation (T07)


def test_output_must_echo_the_requested_service() -> None:
    other = ServiceStatus(service_name="b", status="healthy", error_rate=0, latency_ms=1)
    observation = validate_output(
        get_tool("get_service_status"), ServiceStatusInput(service_name="a"), other
    )
    assert error_code_of(observation) == ErrorCode.INVALID_TOOL_OUTPUT


async def test_unexpected_handler_exception_is_contained(
    monkeypatch: pytest.MonkeyPatch, fixtures: Fixtures
) -> None:
    async def crash(_: Fixtures, __: ServiceStatusInput) -> None:
        raise RuntimeError("secret internal detail")

    replace_status_tool(monkeypatch, crash)
    observation = await run_tool("get_service_status", {"service_name": "a"}, fixtures)
    assert error_code_of(observation) == ErrorCode.TOOL_ERROR
    assert "secret internal detail" not in str(observation)


async def test_approval_gated_tool_cannot_be_dispatched(fixtures: Fixtures) -> None:
    draft = {"title": "t", "description": "d", "severity": "P2"}
    with pytest.raises(ApprovalRequired):
        await run_tool("create_incident", draft, fixtures)
