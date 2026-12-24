"""Mock operational tools backed by local JSONL fixtures.

Read tools are async so the executor can enforce timeouts uniformly. The
incident write lives here too, but it only runs inside the approval
transaction and is never reachable from the agent loop.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from app.schemas import (
    EXCERPT_CHARS,
    MAX_SEARCH_RESULTS,
    ErrorCode,
    Runbook,
    SearchHit,
    SearchInput,
    SearchOutput,
    ServiceStatus,
    ServiceStatusInput,
)

STOPWORDS = frozenset(
    {"a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "i"}
    | {"if", "in", "is", "it", "of", "on", "or", "the", "to", "what", "when", "with"}
)
_TOKEN = re.compile(r"[a-z0-9]+")


class ToolError(Exception):
    """A typed tool failure. `retryable` separates transient from permanent errors."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class Fixtures:
    runbooks: tuple[Runbook, ...]
    services: Mapping[str, ServiceStatus]


def read_jsonl[M: BaseModel](path: Path, model: type[M]) -> list[M]:
    records: list[M] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(model.model_validate(json.loads(line)))
        except ValueError as exc:
            raise ValueError(f"{path.name}:{line_no}: {exc}") from exc
    return records


def load_fixtures(data_dir: Path) -> Fixtures:
    runbooks = read_jsonl(data_dir / "knowledge_base.jsonl", Runbook)
    services = read_jsonl(data_dir / "services.jsonl", ServiceStatus)
    _require_unique([r.id for r in runbooks], "runbook id")
    _require_unique([s.service_name for s in services], "service_name")
    return Fixtures(
        runbooks=tuple(sorted(runbooks, key=lambda r: r.id)),
        services={s.service_name: s for s in services},
    )


def _require_unique(values: list[str], label: str) -> None:
    seen: set[str] = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {label}: {value}")
        seen.add(value)


def tokenize(text: str) -> set[str]:
    """Distinct lowercase `[a-z0-9]+` tokens of `text`, without STOPWORDS."""
    return set(_TOKEN.findall(text.lower())) - STOPWORDS


async def search_knowledge_base(fixtures: Fixtures, args: SearchInput) -> SearchOutput:
    """Rank runbooks by the number of distinct query tokens found in title and body.

    Highest score first, ties broken by runbook id, zero scores dropped.
    """
    query = tokenize(args.query)
    scored = [(len(query & tokenize(f"{r.title} {r.body}")), r) for r in fixtures.runbooks]
    ranked = sorted((pair for pair in scored if pair[0] > 0), key=lambda p: (-p[0], p[1].id))
    return SearchOutput(
        results=[
            SearchHit(id=r.id, title=r.title, excerpt=r.body[:EXCERPT_CHARS])
            for _, r in ranked[:MAX_SEARCH_RESULTS]
        ]
    )


async def get_service_status(fixtures: Fixtures, args: ServiceStatusInput) -> ServiceStatus:
    status = fixtures.services.get(args.service_name)
    if status is None:
        raise ToolError(ErrorCode.SERVICE_NOT_FOUND, f"Unknown service: {args.service_name}")
    return status
