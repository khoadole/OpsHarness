"""Opt-in smoke test against the real OpenAI API (paid). Skipped by default.

Run with: OPENAI_LIVE_TEST=1 uv run pytest -q -m live
It reads OPENAI_API_KEY and OPENAI_MODEL from the environment or .env.
"""

import asyncio
import os

import pytest

from app.agent.harness import Harness
from app.agent.state import AgentState, RunStatus
from app.config import Settings
from app.database import Database
from app.llm.provider import OpenAIProvider
from app.tools.implementations import Fixtures
from tests.conftest import new_state

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("OPENAI_LIVE_TEST") != "1", reason="set OPENAI_LIVE_TEST=1"),
]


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

    objective = "Check payment-service and open an incident if it is unhealthy."
    harness = Harness(provider, fixtures, timeouts, checkpoint=checkpoint)
    state = await harness.run(new_state(objective))

    print(f"status={state.status} reason={state.termination_reason} steps={state.step_count}")
    for step in state.steps:
        print(step.ordinal, step.tool_name, step.error_code, step.input_tokens, step.output_tokens)
    assert any(step.tool_name == "get_service_status" for step in state.steps)
    assert state.status in {RunStatus.WAITING_APPROVAL, RunStatus.COMPLETED}
    assert db.list_incidents() == []
