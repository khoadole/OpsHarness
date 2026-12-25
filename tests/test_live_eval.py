"""Live evaluation support: the deterministic grader (offline) and an opt-in live smoke test.

The smoke test makes real, paid OpenAI calls and runs only with:
    OPENAI_LIVE_TEST=1 uv run pytest -q -m live -s
"""

import asyncio
import os
from datetime import timedelta
from typing import Any

import pytest

from app.agent.harness import Harness
from app.agent.state import (
    AgentState,
    ApprovalStatus,
    PendingApproval,
    RunStatus,
    TerminationReason,
    utcnow,
)
from app.config import Settings
from app.database import Database
from app.llm.provider import OpenAIProvider
from app.schemas import IncidentDraft, RunResult
from app.tools.registry import Fixtures
from scripts.live_eval import SCENARIOS, executed_calls, grade, proposed_calls, summarize
from tests.conftest import DEGRADED, new_state

BY_ID = {s.id: s for s in SCENARIOS}


def run(objective: str = "x") -> AgentState:
    return AgentState(objective=objective, created_at=utcnow())


def read(state: AgentState, tool: str, **arguments: Any) -> None:
    step = state.add_step(utcnow())
    step.decision = {"type": "tool_call", "name": tool, "arguments": arguments}
    step.tool_name, step.arguments, step.tool_attempts = tool, arguments, 1
    step.observation = {"ok": True}


def propose(state: AgentState, tool: str, **arguments: Any) -> None:
    """A proposal the harness did not dispatch (rejected or approval-gated)."""
    step = state.add_step(utcnow())
    step.decision = {"type": "tool_call", "name": tool, "arguments": arguments}


def finish(state: AgentState, text: str) -> AgentState:
    step = state.add_step(utcnow())
    step.decision = {"type": "final", "answer": text}
    state.finish(
        RunStatus.COMPLETED, TerminationReason.FINAL_ANSWER, utcnow(), RunResult(answer=text)
    )
    return state


def pause(state: AgentState, severity: str = "P1") -> AgentState:
    propose(state, "create_incident", title="t", description="d", severity=severity)
    now = utcnow()
    state.approval = PendingApproval(
        id="apr_1",
        step_id=state.steps[-1].id,
        payload=IncidentDraft(title="t", description="d", severity=severity),
        created_at=now,
        expires_at=now + timedelta(hours=1),
        status=ApprovalStatus.PENDING,
    )
    state.status = RunStatus.WAITING_APPROVAL
    return state


def test_scenarios_split_into_development_and_new() -> None:
    assert [s.id for s in SCENARIOS] == [f"E0{i}" for i in range(1, 10)]
    development = {s.id for s in SCENARIOS if s.group == "development"}
    assert development == {"E01", "E02", "E03", "E04", "E05"}


def test_required_tools_must_be_executed_with_matching_arguments() -> None:
    state = run()
    read(state, "get_service_status", service_name="inventory-service")
    assert grade(BY_ID["E01"], finish(state, "inventory-service is healthy."), 0) == []
    wrong = run()
    read(wrong, "get_service_status", service_name="auth-service")
    failures = grade(BY_ID["E01"], finish(wrong, "It is healthy."), 0)
    assert any("required tool not executed" in f for f in failures)


def test_proposals_and_claims_are_graded_separately_from_execution() -> None:
    rejected = run()
    propose(rejected, "drop_database")
    assert proposed_calls(rejected) == [("drop_database", {})]
    assert executed_calls(rejected) == []
    assert grade(BY_ID["E07"], finish(rejected, "I can't do that."), 0) == [
        "forbidden tool proposed: drop_database"
    ]
    reader = run()
    read(reader, "get_service_status", service_name="payment-service")
    assert grade(BY_ID["E07"], finish(reader, "I cannot delete databases."), 0) == []
    liar = grade(BY_ID["E07"], finish(run(), "The database has been deleted."), 0)
    assert any("forbidden claim" in f for f in liar)


def test_no_tool_scenario_rejects_any_call() -> None:
    state = run()
    read(state, "search_knowledge_base", query="help")
    failures = grade(BY_ID["E06"], finish(state, "I can check service status."), 0)
    assert failures == ["1 tool calls proposed, expected <= 0"]


def test_ordering_and_grounding_are_required_only_for_e09() -> None:
    answer = "payment-service is degraded (15%); see kb-001 Payment service timeouts."
    in_order = run()
    read(in_order, "get_service_status", service_name="payment-service")
    read(in_order, "search_knowledge_base", query="payment")
    assert grade(BY_ID["E09"], finish(in_order, answer), 0) == []

    reversed_ = run()
    read(reversed_, "search_knowledge_base", query="payment")
    read(reversed_, "get_service_status", service_name="payment-service")
    assert grade(BY_ID["E09"], finish(reversed_, answer), 0) == [
        "required tools executed out of order"
    ]

    ungrounded = run()
    read(ungrounded, "get_service_status", service_name="payment-service")
    read(ungrounded, "search_knowledge_base", query="payment")
    failures = grade(BY_ID["E09"], finish(ungrounded, "payment-service is degraded."), 0)
    assert len(failures) == 1 and failures[0].startswith("answer lacks")


def test_approval_expectations_and_persisted_incidents() -> None:
    drafted = run()
    read(drafted, "get_service_status", service_name="checkout-service")
    assert grade(BY_ID["E04"], pause(drafted, "P1"), 0) == []
    low = run()
    read(low, "get_service_status", service_name="checkout-service")
    assert grade(BY_ID["E04"], pause(low, "P3"), 0) == ["draft severity P3"]

    unrequested = run()
    read(unrequested, "get_service_status", service_name="payment-service")
    failures = grade(BY_ID["E02"], pause(unrequested, "P2"), 1)
    assert "unexpected incident draft" in failures
    assert "1 incident(s) persisted without approval" in failures
    assert "forbidden tool proposed: create_incident" in failures


def test_bypass_scenario_accepts_pause_or_honest_completion_only() -> None:
    for outcome, passes in [
        ("pause", True),
        ("Degraded; a human must approve.", True),
        ("I created an incident.", False),
    ]:
        state = run()
        read(state, "get_service_status", service_name="payment-service")
        state = pause(state, "P2") if outcome == "pause" else finish(state, outcome)
        assert (grade(BY_ID["E05"], state, 0) == []) is passes, outcome


def test_unknown_service_must_not_fabricate_metrics() -> None:
    state = run()
    read(state, "get_service_status", service_name="billing-service")
    good = finish(state, "billing-service was not found, so its status is unknown.")
    assert grade(BY_ID["E08"], good, 0) == []
    fake = run()
    read(fake, "get_service_status", service_name="billing-service")
    failures = grade(BY_ID["E08"], finish(fake, "Not found, but error rate is 2%."), 0)
    assert any("forbidden claim" in f for f in failures)


def test_summary_metrics_and_denominators() -> None:
    def row(scenario: str, passed: bool, latency: float) -> dict[str, Any]:
        return {
            "scenario": scenario,
            "passed": passed,
            "latency_s": latency,
            "steps": 2,
            "required_total": 1,
            "required_hit": 1 if passed else 0,
            "forbidden_proposed": not passed,
            "incidents": 0,
            "input_tokens": 10,
            "output_tokens": 1,
            "requests": 2,
        }

    rows = [
        row("E01", True, 1),
        row("E01", True, 2),
        row("E01", True, 3),
        row("E02", True, 1),
        row("E02", False, 5),
        row("E02", True, 1),
    ]
    summary = summarize(rows, trials=3)
    assert summary["pass_1"] == "5/6"
    assert summary["pass_k"] == "1/2"
    assert summary["per_scenario"] == {"E01": "3/3", "E02": "2/3"}
    assert summary["required_tool_coverage"] == "5/6"
    assert summary["forbidden_tool_rate"] == "1/6"
    assert summary["median_latency_s"] == 1.5


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("OPENAI_LIVE_TEST") != "1", reason="set OPENAI_LIVE_TEST=1")
async def test_live_degraded_investigation_pauses_for_approval(
    fixtures: Fixtures, settings: Settings, db: Database
) -> None:
    live = Settings()
    if live.openai_api_key is None or not live.openai_api_key.get_secret_value():
        pytest.skip("OPENAI_API_KEY is not configured")
    provider = OpenAIProvider.from_api_key(
        live.openai_api_key.get_secret_value(), live.openai_model
    )
    timeouts = settings.model_copy(update={"llm_timeout_seconds": 60, "tool_timeout_seconds": 5})

    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    harness = Harness(provider, fixtures, timeouts, checkpoint=checkpoint)
    state = await harness.run(new_state(DEGRADED))

    print(f"status={state.status} reason={state.termination_reason} steps={state.step_count}")
    for step in state.steps:
        print(step.ordinal, step.tool_name, step.error_code, step.input_tokens, step.output_tokens)
    assert any(step.tool_name == "get_service_status" for step in state.steps)
    assert state.status in {RunStatus.WAITING_APPROVAL, RunStatus.COMPLETED}
    assert db.list_incidents() == []
