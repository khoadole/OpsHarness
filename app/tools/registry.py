"""The three mock tools, their contracts and the allowlist the model may call.

Read tools are async so the executor can enforce timeouts uniformly. The incident
write is a plain function that only the approval transaction calls; its registry entry
has no handler, so the agent loop can propose it but never dispatch it.
"""

import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.agent.state import new_id
from app.database import IncidentRow
from app.schemas import (
    EXCERPT_CHARS,
    MAX_SEARCH_RESULTS,
    ErrorCode,
    IncidentDraft,
    IncidentReceipt,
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
    duplicates = sorted(value for value, count in Counter(values).items() if count > 1)
    if duplicates:
        raise ValueError(f"duplicate {label}: {', '.join(duplicates)}")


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


def create_incident(
    session: Session, approval_id: str, draft: IncidentDraft, now: datetime
) -> IncidentReceipt:
    """Mock incident write. Called only inside the approval transaction, which commits it.

    The unique approval_id column makes a second incident for one approval impossible.
    """
    row = IncidentRow(
        id=new_id("inc"),
        approval_id=approval_id,
        title=draft.title,
        description=draft.description,
        severity=draft.severity,
        created_at=now,
    )
    session.add(row)
    session.flush()
    return IncidentReceipt(
        incident_id=row.id,
        approval_id=row.approval_id,
        severity=draft.severity,
        created_at=row.created_at,
    )


# Registry

Handler = Callable[[Fixtures, Any], Awaitable[object]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Handler | None
    """None means the model may only propose the call; it is never dispatched."""

    @property
    def requires_approval(self) -> bool:
        return self.handler is None


class ToolCallError(Exception):
    """The model named an unknown tool or supplied invalid arguments."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


REGISTRY: Mapping[str, ToolSpec] = MappingProxyType(
    {
        spec.name: spec
        for spec in (
            ToolSpec(
                name="search_knowledge_base",
                description="Keyword search over operational runbooks. Returns up to five hits.",
                input_model=SearchInput,
                output_model=SearchOutput,
                handler=search_knowledge_base,
            ),
            ToolSpec(
                name="get_service_status",
                description="Current health, error rate and latency of one service.",
                input_model=ServiceStatusInput,
                output_model=ServiceStatus,
                handler=get_service_status,
            ),
            ToolSpec(
                name="create_incident",
                description=(
                    "Propose an incident. Nothing is created until a human operator "
                    "approves the exact draft."
                ),
                input_model=IncidentDraft,
                output_model=IncidentReceipt,
                handler=None,
            ),
        )
    }
)


def get_tool(name: str) -> ToolSpec:
    spec = REGISTRY.get(name)
    if spec is None:
        raise ToolCallError(ErrorCode.UNKNOWN_TOOL, f"Unknown tool {name[:64]!r}.")
    return spec


def validate_arguments(spec: ToolSpec, arguments: object) -> BaseModel:
    try:
        return spec.input_model.model_validate(arguments)
    except ValidationError as exc:
        raise ToolCallError(ErrorCode.INVALID_ARGUMENTS, describe_validation_error(exc)) from exc


def describe_validation_error(exc: ValidationError, limit: int = 300) -> str:
    """A short, model-safe summary that omits the rejected input values."""
    parts = [f"{'.'.join(map(str, e['loc'])) or 'value'}: {e['msg']}" for e in exc.errors()]
    return "; ".join(parts)[:limit]
