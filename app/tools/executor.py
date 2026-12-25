"""Executes validated read calls with timeouts, bounded retries and output validation."""

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from app.schemas import ErrorCode
from app.tools.registry import Fixtures, ToolError, ToolSpec, describe_validation_error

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


class ApprovalRequired(Exception):
    """Raised if anything tries to dispatch an approval-gated tool directly."""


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
            if on_attempt:
                on_attempt(attempt, int((budget.clock() - started) * 1000), outcome)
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
        else:
            if on_attempt:
                on_attempt(attempt, int((budget.clock() - started) * 1000), "success")
            return result


def error_observation(code: str, message: str) -> Observation:
    return {"error": {"code": str(code), "message": message}}


def error_code_of(observation: Observation | None) -> str | None:
    error = (observation or {}).get("error")
    return str(error["code"]) if isinstance(error, dict) else None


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
) -> Observation:
    """Execute one read tool and return its observation.

    Raises BudgetExhausted when time runs out. Every other failure becomes a typed
    error observation, so the model can react to missing evidence.
    """
    handler = spec.handler
    if handler is None:
        raise ApprovalRequired(spec.name)
    try:
        output = await with_retries(
            lambda: handler(fixtures, args),
            attempt_timeout=attempt_timeout,
            retries=retries,
            budget=budget,
            sleep=sleep,
            on_attempt=on_attempt,
        )
    except BudgetExhausted:
        raise
    except RetriesExhausted as exc:
        verb = "timed out" if isinstance(exc.last_error, TimeoutError) else "failed"
        message = f"{spec.name} {verb} after {exc.attempts} attempts; the evidence is unavailable."
        return error_observation(ErrorCode.TOOL_UNAVAILABLE, message)
    except ToolError as exc:
        return error_observation(exc.code, exc.message)
    except Exception:
        return error_observation(ErrorCode.TOOL_ERROR, f"{spec.name} failed unexpectedly.")
    return validate_output(spec, args, output)


def validate_output(spec: ToolSpec, args: BaseModel, output: object) -> Observation:
    """Validate against the output schema; fields echoed from the input must match it."""
    raw = output.model_dump(mode="json") if isinstance(output, BaseModel) else output
    try:
        observation = spec.output_model.model_validate(raw).model_dump(mode="json")
    except ValidationError as exc:
        detail = describe_validation_error(exc)
    else:
        mismatched = [
            key
            for key, expected in args.model_dump(mode="json").items()
            if key in observation and observation[key] != expected
        ]
        if not mismatched:
            return observation
        detail = f"{', '.join(mismatched)} does not match the request"
    message = f"{spec.name} returned invalid output ({detail})."
    return error_observation(ErrorCode.INVALID_TOOL_OUTPUT, message)
