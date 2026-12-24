"""T27 and T34: mock tool contracts and schemas."""

import pytest
from pydantic import ValidationError

from app.schemas import (
    EXCERPT_CHARS,
    MAX_SEARCH_RESULTS,
    IncidentDraft,
    Runbook,
    SearchInput,
    ServiceStatus,
    ServiceStatusInput,
)
from app.tools.implementations import (
    Fixtures,
    ToolError,
    get_service_status,
    search_knowledge_base,
    tokenize,
)


def tiny(*runbooks: tuple[str, str, str]) -> Fixtures:
    return Fixtures(
        runbooks=tuple(Runbook(id=i, title=t, body=b) for i, t, b in runbooks),
        services={},
    )


# Input and output schemas


@pytest.mark.parametrize("query", ["", "   ", "x" * 257])
def test_search_input_rejects_bad_query(query: str) -> None:
    with pytest.raises(ValidationError):
        SearchInput(query=query)


def test_search_input_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        SearchInput.model_validate({"query": "payment", "limit": 50})


def test_service_name_is_normalized() -> None:
    assert ServiceStatusInput(service_name="  Payment-Service ").service_name == "payment-service"


@pytest.mark.parametrize("name", ["", "pay ment", "payment_service", "x" * 65, "../etc"])
def test_service_name_rejects_bad_values(name: str) -> None:
    with pytest.raises(ValidationError):
        ServiceStatusInput(service_name=name)


def test_service_status_rejects_out_of_range_error_rate() -> None:
    with pytest.raises(ValidationError):
        ServiceStatus(service_name="a", status="healthy", error_rate=1.5, latency_ms=1)


@pytest.mark.parametrize(
    "draft",
    [
        {"title": "", "description": "d", "severity": "P2"},
        {"title": "t", "description": "d", "severity": "P9"},
        {"title": "t", "description": "d", "severity": "P2", "approval_id": "x"},
        {"title": "t" * 121, "description": "d", "severity": "P2"},
    ],
)
def test_incident_draft_rejects_bad_payload(draft: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        IncidentDraft.model_validate(draft)


# tokenize


def test_tokenize_lowercases_splits_and_drops_stopwords() -> None:
    assert tokenize("Payment-Service is DOWN, check the pool!") == {
        "payment",
        "service",
        "down",
        "check",
        "pool",
    }


def test_tokenize_empty() -> None:
    assert tokenize("  ... ") == set()


# search_knowledge_base


async def test_search_ranks_by_distinct_matching_tokens() -> None:
    fx = tiny(
        ("kb-001", "Disk", "disk full"),
        ("kb-002", "Payment latency", "payment latency payment latency"),
        ("kb-003", "Payment", "nothing else"),
    )
    out = await search_knowledge_base(fx, SearchInput(query="payment latency"))
    assert [h.id for h in out.results] == ["kb-002", "kb-003"]


async def test_search_breaks_ties_by_id() -> None:
    fx = tiny(("kb-009", "cache", "x"), ("kb-002", "cache", "y"), ("kb-005", "cache", "z"))
    out = await search_knowledge_base(fx, SearchInput(query="cache"))
    assert [h.id for h in out.results] == ["kb-002", "kb-005", "kb-009"]


async def test_search_matches_title_and_body() -> None:
    fx = tiny(("kb-001", "Queue", "backlog"), ("kb-002", "Other", "queue"))
    out = await search_knowledge_base(fx, SearchInput(query="queue backlog"))
    assert [h.id for h in out.results] == ["kb-001", "kb-002"]


async def test_search_limits_results_and_truncates_excerpt() -> None:
    fx = tiny(*[(f"kb-{i:03d}", "cache", "c" * 900) for i in range(1, 9)])
    out = await search_knowledge_base(fx, SearchInput(query="cache"))
    assert len(out.results) == MAX_SEARCH_RESULTS
    assert all(len(h.excerpt) == EXCERPT_CHARS for h in out.results)


async def test_search_stopwords_alone_match_nothing() -> None:
    fx = tiny(("kb-001", "The service", "is a thing"))
    out = await search_knowledge_base(fx, SearchInput(query="the is a"))
    assert out.results == []


async def test_search_dataset_payment(fixtures: Fixtures) -> None:
    out = await search_knowledge_base(fixtures, SearchInput(query="payment-service degraded"))
    assert out.results[0].id == "kb-001"


async def test_search_dataset_knowledge_question(fixtures: Fixtures) -> None:
    query = "How do I handle database connection pool exhaustion?"
    out = await search_knowledge_base(fixtures, SearchInput(query=query))
    assert out.results[0].id == "kb-003"


async def test_search_dataset_no_match(fixtures: Fixtures) -> None:
    query = "Explain quantum flux capacitor calibration."
    out = await search_knowledge_base(fixtures, SearchInput(query=query))
    assert out.results == []


# get_service_status


async def test_status_returns_fixture_record(fixtures: Fixtures) -> None:
    out = await get_service_status(fixtures, ServiceStatusInput(service_name="Payment-Service"))
    assert out == ServiceStatus(
        service_name="payment-service", status="degraded", error_rate=0.15, latency_ms=3500
    )


async def test_status_unknown_service_is_permanent_error(fixtures: Fixtures) -> None:
    with pytest.raises(ToolError) as exc:
        await get_service_status(fixtures, ServiceStatusInput(service_name="billing-service"))
    assert exc.value.code == "SERVICE_NOT_FOUND"
    assert exc.value.retryable is False
