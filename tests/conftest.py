import asyncio
import socket
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from app.agent.harness import Harness
from app.agent.state import AgentState, utcnow
from app.config import Settings
from app.database import Database
from app.llm.mock import RuleBasedProvider
from app.tools import registry
from app.tools.registry import Fixtures, load_fixtures

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(autouse=True)
def no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The offline suite must never reach the network (for example a real OpenAI call)."""
    if request.node.get_closest_marker("live"):
        return
    real_connect = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> None:
        if isinstance(address, tuple):
            raise RuntimeError(f"Network access blocked in tests: {address!r}")
        real_connect(self, address)

    def no_dns(host: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"Network access blocked in tests: DNS lookup for {host!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded)
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)


@pytest.fixture(autouse=True)
def isolated_environment(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings must not pick up variables exported in the developer's shell."""
    if request.node.get_closest_marker("live"):
        return
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(scope="session")
def fixtures() -> Fixtures:
    return load_fixtures(DATA_DIR)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Isolated settings that never read the developer's .env file."""
    return Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        data_dir=DATA_DIR,
        tool_timeout_seconds=0.2,
        llm_timeout_seconds=0.2,
    )


def new_state(objective: str = "Check payment-service.") -> AgentState:
    return AgentState(objective=objective, created_at=utcnow())


@pytest.fixture
def db(settings: Settings) -> Database:
    database = Database(settings.database_url)
    database.create_schema()
    return database


# Shared helpers


DEGRADED = "Check payment-service and open an incident if it is unhealthy."


class FakeClock:
    """A monotonic clock that only moves when the test (or a fake sleep) moves it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


async def no_sleep(_: float) -> None:
    return None


def replace_status_tool(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    """Swap the get_service_status handler for a test double (spy, fault or slow)."""
    spec = registry.REGISTRY["get_service_status"]
    tools = dict(registry.REGISTRY)
    tools["get_service_status"] = replace(spec, handler=handler)
    monkeypatch.setattr(registry, "REGISTRY", MappingProxyType(tools))


def make_harness(provider: Any, fixtures: Fixtures, settings: Settings, **kwargs: Any) -> Harness:
    kwargs.setdefault("sleep", no_sleep)
    return Harness(provider, fixtures, settings, **kwargs)


async def persisted_run(
    db: Database,
    fixtures: Fixtures,
    settings: Settings,
    objective: str = DEGRADED,
    provider: Any | None = None,
) -> AgentState:
    """Run an agent with database checkpoints, like the API does."""

    async def checkpoint(state: AgentState) -> None:
        await asyncio.to_thread(db.save_state, state)

    harness = Harness(provider or RuleBasedProvider(), fixtures, settings, checkpoint=checkpoint)
    return await harness.run(new_state(objective))


def incident_count(db: Database) -> int:
    return len(db.list_incidents())
