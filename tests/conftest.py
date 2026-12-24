import socket
from pathlib import Path
from typing import Any

import pytest

from app.agent.state import AgentState, utcnow
from app.config import Settings
from app.database import Database
from app.tools.implementations import Fixtures, load_fixtures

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
