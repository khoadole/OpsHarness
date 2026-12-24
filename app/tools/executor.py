"""Dispatches validated read calls with timeouts, bounded retries and output validation."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ValidationError

from app.schemas import ErrorCode
from app.tools.implementations import Fixtures, ToolError
from app.tools.registry import ToolSpec, describe_validation_error

Observation = dict[str, Any]
AttemptHook = Callable[[int, int, str], None]
"""Called after every attempt with (attempt number, duration in ms, outcome)."""

BACKOFF_BASE_SECONDS = 0.2


class Budget:
    """Cumulative active-time budget measured with a monotonic clock."""

    def __init__(
        self, limit_seconds: float, spent_ms: int = 0, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.clock = clock
        self._limit = limit_seconds
        self._spent_before = spent_ms / 1000
        self._started = clock()

    def elapsed(self) -> float:
        return self._spent_before + (self.clock() - self._started)

    def remaining(self) -> float:
        return self._limit - self.elapsed()

    def expired(self) -> bool:
        return self.remaining() <= 0

    def spent_ms(self) -> int:
        return int(self.elapsed() * 1000)


class BudgetExhausted(Exception):
    """No active time left for another attempt or backoff."""


class RetriesExhausted(Exception):
    def __init__(self, attempts: int, last_error: Exception) -> None:
        super().__init__(f"failed after {attempts} attempts: {type(last_error).__name__}")
        self.attempts = attempts
        self.last_error = last_error


def is_retryable(exc: Exception) -> bool:
    """Timeouts and errors flagged `retryable=True` are transient; everything else is not."""
    return isinstance(exc, TimeoutError) or getattr(exc, "retryable", False) is True


async def with_retries[T](
    operation: Callable[[], Awaitable[T]],
    *,
    attempt_timeout: float,
    retries: int,
    budget: Budget,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_attempt: AttemptHook | None = None,
    jitter: Callable[[], float] = random.random,
) -> T:
    """Run `operation` with a per-attempt timeout and exponential backoff.

    Permanent errors are re-raised immediately. Every timeout and backoff is clamped
    to the remaining budget, so the budget is never overrun by more than one attempt.
    """
    attempt = 0
    while True:
        attempt += 1
        remaining = budget.remaining()
        if remaining <= 0:
            raise BudgetExhausted
        started = budget.clock()
        try:
            result = await asyncio.wait_for(operation(), timeout=min(attempt_timeout, remaining))
        except Exception as exc:
            outcome = "timeout" if isinstance(exc, TimeoutError) else type(exc).__name__
            _report(on_attempt, attempt, budget.clock() - started, outcome)
            if budget.expired():
                raise BudgetExhausted from exc
            if not is_retryable(exc):
                raise
            if attempt > retries:
                raise RetriesExhausted(attempt, exc) from exc
            delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1) + jitter())
            if delay >= budget.remaining():
                raise BudgetExhausted from exc
            await sleep(delay)
            continue
        _report(on_attempt, attempt, budget.clock() - started, "success")
        return result


def _report(hook: AttemptHook | None, attempt: int, seconds: float, outcome: str) -> None:
    if hook is not None:
        hook(attempt, int(seconds * 1000), outcome)


class ApprovalRequired(Exception):
    """Raised if anything tries to dispatch an approval-gated tool directly."""


@dataclass(frozen=True)
class ToolResult:
    observation: Observation
    error_code: str | None = None
    attempts: int = 1


def error_observation(code: str, message: str) -> Observation:
    return {"error": {"code": str(code), "message": message}}


async def execute_tool(
    spec: ToolSpec,
    args: BaseModel,
    fixtures: Fixtures,
    *,
    budget: Budget,
    attempt_timeout: float,
    retries: int,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_attempt: AttemptHook | None = None,
) -> ToolResult:
    """Execute one read tool. Raises BudgetExhausted; every other failure is an observation."""
    handler = spec.handler
    if handler is None:
        raise ApprovalRequired(spec.name)
    attempts = 0

    def count(attempt: int, duration_ms: int, outcome: str) -> None:
        nonlocal attempts
        attempts = attempt
        if on_attempt is not None:
            on_attempt(attempt, duration_ms, outcome)

    try:
        output = await with_retries(
            lambda: handler(fixtures, args),
            attempt_timeout=attempt_timeout,
            retries=retries,
            budget=budget,
            sleep=sleep,
            on_attempt=count,
        )
    except BudgetExhausted:
        raise
    except RetriesExhausted as exc:
        verb = "timed out" if isinstance(exc.last_error, TimeoutError) else "failed"
        message = f"{spec.name} {verb} after {exc.attempts} attempts; the evidence is unavailable."
        return _error(ErrorCode.TOOL_UNAVAILABLE, message, attempts)
    except ToolError as exc:
        return _error(exc.code, exc.message, attempts)
    except Exception:
        return _error(ErrorCode.TOOL_ERROR, f"{spec.name} failed unexpectedly.", attempts)
    return replace(validate_output(spec, args, output), attempts=attempts)


def _error(code: str, message: str, attempts: int) -> ToolResult:
    return ToolResult(error_observation(code, message), code, attempts)


def validate_output(spec: ToolSpec, args: BaseModel, output: object) -> ToolResult:
    """Validate against the output schema; fields echoed from the input must match it."""
    raw = output.model_dump(mode="json") if isinstance(output, BaseModel) else output
    try:
        observation = spec.output_model.model_validate(raw).model_dump(mode="json")
    except ValidationError as exc:
        return _invalid_output(spec, describe_validation_error(exc))
    for key, expected in args.model_dump(mode="json").items():
        if key in observation and observation[key] != expected:
            return _invalid_output(spec, f"{key} does not match the request")
    return ToolResult(observation)


def _invalid_output(spec: ToolSpec, detail: str) -> ToolResult:
    message = f"{spec.name} returned invalid output ({detail})."
    return ToolResult(
        error_observation(ErrorCode.INVALID_TOOL_OUTPUT, message), ErrorCode.INVALID_TOOL_OUTPUT
    )
