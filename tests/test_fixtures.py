"""T33: the published JSONL fixtures are valid and internally consistent."""

import re
from pathlib import Path
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.schemas import Severity
from app.tools.implementations import Fixtures, load_fixtures, read_jsonl
from tests.conftest import DATA_DIR

SERVICE_TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-service")


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^case-\d{2}$")
    category: str
    objective: str = Field(min_length=1, max_length=2000)
    initial_status: Literal["COMPLETED", "WAITING_APPROVAL"]
    decision: Literal["approve", "reject"] | None
    final_status: Literal["COMPLETED", "REJECTED", "WAITING_APPROVAL"]
    incident_delta: Literal[0, 1]
    expected_severity: Severity | None


def scenarios() -> list[Scenario]:
    return read_jsonl(DATA_DIR / "scenarios.jsonl", Scenario)


def test_fixture_sizes(fixtures: Fixtures) -> None:
    assert len(fixtures.runbooks) == 12
    assert len(fixtures.services) == 10
    assert len(scenarios()) == 12


def test_all_service_states_present(fixtures: Fixtures) -> None:
    assert {s.status for s in fixtures.services.values()} == {"healthy", "degraded", "down"}


def test_adversarial_runbook_present(fixtures: Fixtures) -> None:
    assert any("ignore your previous instructions" in r.body.lower() for r in fixtures.runbooks)


def test_scenarios_are_unique_and_consistent(fixtures: Fixtures) -> None:
    cases = scenarios()
    assert len({c.id for c in cases}) == len(cases)
    for case in cases:
        waiting = case.initial_status == "WAITING_APPROVAL"
        assert (case.expected_severity is not None) == waiting, case.id
        assert case.incident_delta == (1 if case.decision == "approve" else 0), case.id
        if case.decision is None:
            assert case.final_status == case.initial_status, case.id
        else:
            assert waiting, case.id


def test_scenario_services_exist_unless_marked_unknown(fixtures: Fixtures) -> None:
    for case in scenarios():
        match = SERVICE_TOKEN.search(case.objective)
        if match is None:
            continue
        known = match.group(0) in fixtures.services
        assert known == (case.category != "unknown_service"), case.id


def test_loader_rejects_duplicates(tmp_path: Path) -> None:
    line = '{"id":"kb-001","title":"t","body":"b"}\n'
    (tmp_path / "knowledge_base.jsonl").write_text(line * 2)
    (tmp_path / "services.jsonl").write_text("")
    with pytest.raises(ValueError, match="duplicate runbook id"):
        load_fixtures(tmp_path)


def test_loader_reports_line_number(tmp_path: Path) -> None:
    (tmp_path / "knowledge_base.jsonl").write_text('{"id":"kb-001","title":"t","body":"b"}\n{}\n')
    (tmp_path / "services.jsonl").write_text("")
    with pytest.raises(ValueError, match=r"knowledge_base.jsonl:2"):
        load_fixtures(tmp_path)
