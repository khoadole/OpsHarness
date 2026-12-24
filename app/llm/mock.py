"""Offline providers: ScriptedProvider for tests, RuleBasedProvider for demos."""

import re
from collections.abc import Iterable
from typing import Any

from app.agent.state import AgentState
from app.llm.provider import ProviderError, ProviderReply

SERVICE_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-service")


def tool_call(name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_call", "name": name, "arguments": arguments}


def final(answer: str) -> dict[str, Any]:
    return {"type": "final", "answer": answer}


class ScriptedProvider:
    """Replays a fixed script. Exceptions in the script are raised instead of returned.

    `seen` records, for every turn, the observations that were visible to the model.
    """

    name = "scripted"

    def __init__(self, script: Iterable[object]) -> None:
        self._script = list(script)
        self.seen: list[list[dict[str, Any] | None]] = []

    async def decide(self, state: AgentState) -> ProviderReply:
        self.seen.append([step.observation for step in state.steps[:-1]])
        if not self._script:
            raise ProviderError("script exhausted", retryable=False)
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, ProviderReply):
            return item
        return ProviderReply(raw=item, call_id=f"call_{state.step_count}")


class RuleBasedProvider:
    """Deterministic investigator that only reads structured observations.

    It never interprets text inside runbooks, so injected instructions cannot steer it.
    """

    name = "mock"

    async def decide(self, state: AgentState) -> ProviderReply:
        return ProviderReply(raw=next_decision(state), call_id=f"call_{state.step_count}")


def next_decision(state: AgentState) -> dict[str, Any]:
    objective = state.objective.lower()
    status = _last_observation(state, "get_service_status")
    search = _last_observation(state, "search_knowledge_base")
    match = SERVICE_PATTERN.search(objective)

    if match is None:
        if search is None:
            return tool_call("search_knowledge_base", query=state.objective[:256])
        titles = _runbook_titles(search)
        return final(f"Relevant runbooks: {titles}." if titles else "No matching runbooks found.")

    service = match.group(0)
    if status is None:
        return tool_call("get_service_status", service_name=service)
    if "error" in status:
        code = status["error"]["code"]
        return final(
            f"The status of {service} is unknown ({code}). "
            "No incident was proposed because the evidence is missing."
        )

    metrics = (
        f"{service} is {status['status']}: error rate {status['error_rate']:.1%}, "
        f"latency {status['latency_ms']} ms."
    )
    if status["status"] == "healthy":
        return final(f"{metrics} No incident is needed.")
    if search is None:
        return tool_call("search_knowledge_base", query=f"{service} {status['status']}")

    titles = _runbook_titles(search, mentioning=service) or "none found"
    if "incident" not in objective:
        return final(f"{metrics} Relevant runbooks: {titles}.")
    return tool_call(
        "create_incident",
        title=f"{service} is {status['status']}",
        description=f"{metrics} Relevant runbooks: {titles}.",
        severity=severity_for(status),
    )


def severity_for(status: dict[str, Any]) -> str:
    if status["status"] == "down":
        return "P1"
    if status["error_rate"] >= 0.10 or status["latency_ms"] >= 2000:
        return "P2"
    return "P3"


def _last_observation(state: AgentState, tool: str) -> dict[str, Any] | None:
    for step in reversed(state.steps):
        if step.tool_name == tool and step.observation is not None:
            return step.observation
    return None


def _runbook_titles(search: dict[str, Any], mentioning: str | None = None) -> str:
    hits = [
        hit
        for hit in search.get("results", [])
        if mentioning is None or mentioning in hit["excerpt"].lower()
    ]
    return "; ".join(f"{hit['id']} {hit['title']}" for hit in hits[:3])
