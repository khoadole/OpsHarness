from pathlib import Path

import pytest

from app.agent.state import AgentState, utcnow
from app.config import Settings
from app.database import Database
from app.tools.implementations import Fixtures, load_fixtures

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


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
