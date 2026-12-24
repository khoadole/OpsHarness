from pathlib import Path

import pytest

from app.tools.implementations import Fixtures, load_fixtures

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(scope="session")
def fixtures() -> Fixtures:
    return load_fixtures(DATA_DIR)
