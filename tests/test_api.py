"""HTTP contract and observability (T01, T02, T09, T20, T21, T23)."""

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.agent.state import utcnow
from app.config import Settings
from app.llm.mock import ScriptedProvider
from app.llm.provider import ProviderError, ProviderReply
from app.main import create_app

DEGRADED = {"objective": "Check payment-service and open an incident if it is unhealthy."}
HEALTHY = {"objective": "Check inventory-service."}


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def start(client: TestClient, body: dict[str, str] = DEGRADED) -> dict[str, Any]:
    response = client.post("/api/v1/runs", json=body)
    assert response.status_code == 201, response.text
    return response.json()  # type: ignore[no-any-return]


def decide(client: TestClient, run: dict[str, Any], decision: str) -> Any:
    url = f"/api/v1/runs/{run['id']}/approvals/{run['approval']['id']}"
    return client.post(url, json={"decision": decision})


def test_settings_default_to_offline_and_hide_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = Settings(_env_file=None)
    assert (defaults.llm_provider, defaults.openai_api_key) == ("mock", None)
    monkeypatch.setenv("MAX_AGENT_STEPS", "3")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-secret")
    configured = Settings(_env_file=None)
    assert configured.max_agent_steps == 3
    assert "sk-test-secret" not in repr(configured)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, max_agent_steps=0)


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "provider": "mock"}


def test_healthy_run_is_created_and_retrievable(client: TestClient) -> None:
    run = start(client, HEALTHY)
    assert run["status"] == "COMPLETED"
    assert run["termination_reason"] == "FINAL_ANSWER"
    assert run["result"]["incident"] is None
    assert "healthy" in run["result"]["answer"]
    fetched = client.get(f"/api/v1/runs/{run['id']}").json()
    assert fetched["id"] == run["id"] and fetched["status"] == "COMPLETED"


@pytest.mark.parametrize("body", [{"objective": "   "}, {}, {"objective": "x", "priority": 1}])
def test_invalid_objective_is_rejected_before_the_provider(
    settings: Settings, body: dict[str, Any]
) -> None:
    provider = ScriptedProvider([])
    with TestClient(create_app(settings, provider=provider)) as client:
        response = client.post("/api/v1/runs", json=body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert provider.seen == []


def test_degraded_run_waits_and_approval_creates_one_incident(client: TestClient) -> None:
    run = start(client)
    assert run["status"] == "WAITING_APPROVAL"
    assert run["approval"]["tool"] == "create_incident"
    assert run["approval"]["payload"]["severity"] == "P2"
    assert run["result"] is None

    steps = client.get(f"/api/v1/runs/{run['id']}/steps").json()
    assert [s["ordinal"] for s in steps] == [1, 2, 3]
    assert [s["tool_name"] for s in steps] == [
        "get_service_status",
        "search_knowledge_base",
        "create_incident",
    ]
    assert client.get("/api/v1/incidents").json() == []

    approved = decide(client, run, "approve")
    assert approved.status_code == 200
    body = approved.json()
    assert body["status"] == "COMPLETED"
    assert body["approval"]["status"] == "APPROVED"
    incident = body["result"]["incident"]

    replay = decide(client, run, "approve")
    assert replay.status_code == 200
    assert replay.json()["result"]["incident"] == incident

    incidents = client.get("/api/v1/incidents").json()
    assert len(incidents) == 1
    assert incidents[0]["incident_id"] == incident["incident_id"]
    assert incidents[0]["title"] == run["approval"]["payload"]["title"]


def test_rejection_creates_nothing_and_blocks_approval(client: TestClient) -> None:
    run = start(client)
    rejected = decide(client, run, "reject")
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "REJECTED"
    conflict = decide(client, run, "approve")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "DECISION_CONFLICT"
    assert client.get("/api/v1/incidents").json() == []


def test_unrelated_ids_and_replacement_payloads_change_nothing(client: TestClient) -> None:
    run, other = start(client), start(client)
    wrong = client.post(
        f"/api/v1/runs/{other['id']}/approvals/{run['approval']['id']}",
        json={"decision": "approve"},
    )
    assert wrong.status_code == 404
    tampered = client.post(
        f"/api/v1/runs/{run['id']}/approvals/{run['approval']['id']}",
        json={"decision": "approve", "payload": {"severity": "P4"}},
    )
    assert tampered.status_code == 422
    invalid = decide(client, run, "maybe")
    assert invalid.status_code == 422
    assert client.get("/api/v1/incidents").json() == []
    assert client.get(f"/api/v1/runs/{run['id']}").json()["status"] == "WAITING_APPROVAL"


def test_missing_run_is_404(client: TestClient) -> None:
    for path in ("/api/v1/runs/run_missing", "/api/v1/runs/run_missing/steps"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "RUN_NOT_FOUND"


def test_expired_approval_is_410(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    run = start(client)
    later = utcnow() + timedelta(days=2)
    monkeypatch.setattr("app.api.utcnow", lambda: later)
    response = decide(client, run, "approve")
    assert response.status_code == 410
    assert response.json()["error"]["code"] == "APPROVAL_EXPIRED"
    assert client.get(f"/api/v1/runs/{run['id']}").json()["status"] == "EXPIRED"
    assert client.get("/api/v1/incidents").json() == []


def test_pending_approval_survives_app_restart(settings: Settings) -> None:
    with TestClient(create_app(settings)) as first:
        run = start(first)
    with TestClient(create_app(settings)) as second:
        response = decide(second, run, "approve")
        assert response.status_code == 200
        assert response.json()["status"] == "COMPLETED"
        assert len(second.get("/api/v1/incidents").json()) == 1


def test_openai_mode_requires_api_key(settings: Settings) -> None:
    live = settings.model_copy(update={"llm_provider": "openai", "openai_api_key": None})
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"), TestClient(create_app(live)):
        pass


def test_logs_are_correlated_and_never_leak_secrets(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    sentinel = "sk-sentinel-0123456789abcdef"
    secret_settings = settings.model_copy(update={"openai_api_key": SecretStr(sentinel)})

    class LeakyProvider:
        name = "leaky"

        async def decide(self, state: Any) -> ProviderReply:
            raise ProviderError(f"auth failed for key {sentinel}", retryable=False)

    with TestClient(create_app(secret_settings, provider=LeakyProvider())) as client:
        run = start(client, HEALTHY)
        steps = client.get(f"/api/v1/runs/{run['id']}/steps").text
    assert sentinel not in steps and "LLM_UNAVAILABLE" in steps
    assert run["status"] == "FAILED"
    assert run["termination_reason"] == "LLM_UNAVAILABLE"

    output = capsys.readouterr().out
    assert sentinel not in output
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    run_events = [e for e in events if e.get("run_id") == run["id"]]
    names = {e["event"] for e in run_events}
    assert {"run_started", "llm_attempt", "provider_failed", "run_finished"} <= names
    finished = next(e for e in run_events if e["event"] == "run_finished")
    assert finished["termination_reason"] == "LLM_UNAVAILABLE"
    assert all("objective" not in e for e in run_events)


def test_concurrent_http_approvals_create_one_incident(client: TestClient) -> None:
    from concurrent.futures import ThreadPoolExecutor

    run = start(client)
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(lambda _: decide(client, run, "approve"), range(4)))
    assert {r.status_code for r in responses} == {200}
    assert len({r.json()["result"]["incident"]["incident_id"] for r in responses}) == 1
    assert len(client.get("/api/v1/incidents").json()) == 1


def test_trace_events_cover_tools_and_approval(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    with TestClient(create_app(settings)) as client:
        run = start(client)
        decide(client, run, "approve")
    events = [
        json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")
    ]
    tool_attempts = [e for e in events if e["event"] == "tool_attempt"]
    assert {e["tool"] for e in tool_attempts} == {"get_service_status", "search_knowledge_base"}
    assert all(
        {"run_id", "step", "attempt", "duration_ms", "outcome"} <= e.keys() for e in tool_attempts
    )
    requested = next(e for e in events if e["event"] == "approval_requested")
    assert requested["severity"] == "P2" and "description" not in requested
    decided = next(e for e in events if e["event"] == "approval_decided")
    assert decided["run_id"] == run["id"] and decided["decision"] == "approve"


def test_unexpected_errors_use_the_error_envelope(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_: Any, **__: Any) -> None:
        raise RuntimeError("internal detail")

    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        monkeypatch.setattr("app.api.decide_approval", boom)
        response = client.post("/api/v1/runs/r/approvals/a", json={"decision": "approve"})
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL_ERROR", "message": "Unexpected server error."}
    }


def test_run_response_reflects_committed_state_after_checkpoint_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import OperationalError

    from app.agent.state import RunStatus
    from app.database import Database

    real_save = Database.save_state

    def save_then_fail(self: Database, state: Any) -> bool:
        saved = real_save(self, state)
        if state.status is RunStatus.WAITING_APPROVAL:
            raise OperationalError("COMMIT", {}, Exception("connection lost after commit"))
        return saved

    monkeypatch.setattr(Database, "save_state", save_then_fail)
    run = start(client)
    assert run["status"] == "WAITING_APPROVAL"
    assert run["approval"]["status"] == "PENDING"
    monkeypatch.setattr(Database, "save_state", real_save)
    assert decide(client, run, "approve").json()["status"] == "COMPLETED"
