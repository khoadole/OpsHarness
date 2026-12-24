"""T32: every published scenario behaves as documented with RuleBasedProvider."""

import asyncio

import pytest

from app.agent.harness import Harness
from app.agent.policy import decide_approval
from app.agent.state import AgentState, utcnow
from app.config import Settings
from app.database import Database
from app.llm.mock import RuleBasedProvider
from app.tools.implementations import Fixtures
from tests.conftest import new_state
from tests.test_fixtures import Scenario, scenarios


@pytest.mark.parametrize("case", scenarios(), ids=lambda c: c.id)
async def test_scenario_end_to_end(
    case: Scenario, fixtures: Fixtures, settings: Settings, db: Database
) -> None:
    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    harness = Harness(RuleBasedProvider(), fixtures, settings, checkpoint=checkpoint)
    state = await harness.run(new_state(case.objective))
    assert state.status == case.initial_status
    severity = state.approval.payload.severity if state.approval else None
    assert severity == case.expected_severity

    if case.decision is not None:
        assert state.approval is not None
        state = decide_approval(db, state.id, state.approval.id, case.decision, utcnow())
    assert state.status == case.final_status
    assert len(db.list_incidents()) == case.incident_delta
