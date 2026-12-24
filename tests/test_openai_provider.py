"""OpenAI provider against a fake client: no network, no API key."""

import json
from typing import Any

import httpx2
import openai
import pytest
from openai.types.chat import ChatCompletion

from app.agent.harness import Harness
from app.agent.state import RunStatus
from app.config import Settings
from app.llm.provider import (
    MalformedResponse,
    OpenAIProvider,
    ProviderError,
    build_messages,
    reply_from_completion,
    tool_definitions,
)
from app.schemas import ErrorCode
from app.tools.implementations import Fixtures
from tests.conftest import new_state

REQUEST = httpx2.Request("POST", "https://api.openai.test/v1/chat/completions")


def completion(
    content: str | None = None, tool_calls: list[dict[str, Any]] | None = None
) -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 0,
            "model": "test-model",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                    "message": {"role": "assistant", "content": content, "tool_calls": tool_calls},
                }
            ],
            "usage": {"prompt_tokens": 120, "completion_tokens": 15, "total_tokens": 135},
        }
    )


def call(name: str, arguments: str, call_id: str = "call_abc") -> dict[str, Any]:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


class FakeClient:
    """Mimics `client.chat.completions.create` and records every request."""

    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.requests: list[dict[str, Any]] = []
        self.chat = self
        self.completions = self

    async def create(self, **kwargs: Any) -> ChatCompletion:
        self.requests.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        assert isinstance(item, ChatCompletion)
        return item


def provider(responses: list[object]) -> tuple[OpenAIProvider, FakeClient]:
    client = FakeClient(responses)
    return OpenAIProvider("test-model", client), client  # type: ignore[arg-type]


def status_error(cls: type[openai.APIStatusError], status: int) -> openai.APIStatusError:
    return cls("error", response=httpx2.Response(status, request=REQUEST), body=None)


def test_tool_definitions_mirror_registry() -> None:
    definitions = {d["function"]["name"]: d["function"] for d in tool_definitions()}
    assert set(definitions) == {"search_knowledge_base", "get_service_status", "create_incident"}
    params = definitions["create_incident"]["parameters"]
    assert params["additionalProperties"] is False
    assert set(params["required"]) == {"title", "description", "severity"}


def test_tool_call_is_normalized_with_call_id_and_usage() -> None:
    args = json.dumps({"service_name": "payment-service"})
    reply = reply_from_completion(completion(tool_calls=[call("get_service_status", args)]))
    assert reply.raw == {
        "type": "tool_call",
        "name": "get_service_status",
        "arguments": {"service_name": "payment-service"},
    }
    assert reply.call_id == "call_abc"
    assert (reply.input_tokens, reply.output_tokens) == (120, 15)


def test_text_is_a_final_answer() -> None:
    reply = reply_from_completion(completion(content="  payment-service is degraded. "))
    assert reply.raw == {"type": "final", "answer": "payment-service is degraded."}


def test_tool_call_wins_over_text() -> None:
    reply = reply_from_completion(
        completion(content="thinking out loud", tool_calls=[call("get_service_status", "{}")])
    )
    assert isinstance(reply.raw, dict) and reply.raw["type"] == "tool_call"


@pytest.mark.parametrize(
    "bad",
    [
        completion(tool_calls=[call("a", "{}", "c1"), call("b", "{}", "c2")]),
        completion(tool_calls=[call("get_service_status", "{not json")]),
        completion(content="   "),
        completion(content=None),
    ],
)
def test_malformed_completions_are_rejected(bad: ChatCompletion) -> None:
    with pytest.raises(MalformedResponse):
        reply_from_completion(bad)


async def test_request_disables_parallel_tool_calls() -> None:
    llm, client = provider([completion(content="done")])
    await llm.decide(new_state())
    request = client.requests[0]
    assert request["parallel_tool_calls"] is False
    assert request["model"] == "test-model"
    assert len(request["tools"]) == 3


def test_sdk_retries_are_disabled() -> None:
    assert OpenAIProvider.from_api_key("sk-test", "test-model").client.max_retries == 0


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (status_error(openai.RateLimitError, 429), True),
        (status_error(openai.InternalServerError, 503), True),
        (status_error(openai.AuthenticationError, 401), False),
        (status_error(openai.BadRequestError, 400), False),
        (openai.APITimeoutError(request=REQUEST), True),
        (openai.APIConnectionError(request=REQUEST), True),
    ],
)
async def test_sdk_errors_are_classified(error: Exception, retryable: bool) -> None:
    llm, _ = provider([error])
    with pytest.raises(ProviderError) as exc:
        await llm.decide(new_state())
    assert exc.value.retryable is retryable
    assert "sk-" not in str(exc.value)
    if isinstance(error, openai.APIStatusError):
        assert f"HTTP {error.status_code}" in str(exc.value) and "param=" in str(exc.value)


async def test_history_pairs_tool_results_with_call_ids(
    fixtures: Fixtures, settings: Settings
) -> None:
    args = json.dumps({"service_name": "payment-service"})
    llm, client = provider(
        [completion(tool_calls=[call("get_service_status", args, "call_xyz")]), completion("ok")]
    )
    state = await Harness(llm, fixtures, settings).run(new_state())
    assert state.status is RunStatus.COMPLETED
    messages = client.requests[1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool"]
    assert messages[2]["tool_calls"][0]["id"] == "call_xyz"
    assert messages[3]["tool_call_id"] == "call_xyz"
    assert "untrusted_tool_output" in messages[3]["content"]
    assert state.steps[0].input_tokens == 120


async def test_rejected_call_becomes_correction_feedback(
    fixtures: Fixtures, settings: Settings
) -> None:
    llm, client = provider([completion(tool_calls=[call("drop_tables", "{}")]), completion("ok")])
    state = await Harness(llm, fixtures, settings).run(new_state())
    assert state.steps[0].error_code == ErrorCode.UNKNOWN_TOOL
    last = client.requests[1]["messages"][-1]
    assert last["role"] == "user" and "UNKNOWN_TOOL" in last["content"]


async def test_rate_limit_is_retried_by_harness_only(
    fixtures: Fixtures, settings: Settings
) -> None:
    async def no_sleep(_: float) -> None:
        return None

    llm, client = provider([status_error(openai.RateLimitError, 429), completion("ok")])
    state = await Harness(llm, fixtures, settings, sleep=no_sleep).run(new_state())
    assert state.status is RunStatus.COMPLETED
    assert state.steps[0].llm_attempts == 2
    assert len(client.requests) == 2


def test_messages_start_with_policy_and_objective() -> None:
    messages = build_messages(new_state("Check auth-service."))
    assert messages[0]["role"] == "system" and "untrusted" in messages[0]["content"]
    assert messages[1] == {"role": "user", "content": "Objective: Check auth-service."}


async def test_real_client_cannot_reach_network_in_tests() -> None:
    llm = OpenAIProvider.from_api_key("sk-test-not-real", "test-model")
    with pytest.raises(Exception, match="Network access blocked"):
        await llm.decide(new_state())
