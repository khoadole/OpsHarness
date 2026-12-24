"""T32: every published scenario behaves as documented with RuleBasedProvider."""

import pytest

from app.agent.harness import Harness
from app.config import Settings
from app.llm.mock import RuleBasedProvider
from app.tools.implementations import Fixtures
from tests.conftest import new_state
from tests.test_fixtures import Scenario, scenarios


@pytest.mark.parametrize("case", scenarios(), ids=lambda c: c.id)
async def test_scenario_reaches_initial_status(
    case: Scenario, fixtures: Fixtures, settings: Settings
) -> None:
    state = await Harness(RuleBasedProvider(), fixtures, settings).run(new_state(case.objective))
    assert state.status == case.initial_status
    severity = state.approval.payload.severity if state.approval else None
    assert severity == case.expected_severity
