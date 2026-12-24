"""The agent loop: the provider proposes, the harness validates and executes."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import structlog

from app.agent import policy
from app.agent.state import (
    AgentState,
    ExecutionStep,
    PendingApproval,
    RunStatus,
    TerminationReason,
    new_id,
    utcnow,
)
from app.config import Settings, scrub_secrets
from app.llm.provider import (
    MalformedResponse,
    Provider,
    ProviderError,
    ProviderReply,
    parse_decision,
    preview,
)
from app.schemas import ErrorCode, FinalDecision, IncidentDraft, RunResult
from app.tools.executor import (
    AttemptHook,
    Budget,
    BudgetExhausted,
    RetriesExhausted,
    error_observation,
    execute_tool,
    with_retries,
)
from app.tools.implementations import Fixtures
from app.tools.registry import ToolCallError, get_tool, validate_arguments

logger = structlog.get_logger("opsharness.harness")

Checkpoint = Callable[[AgentState], Awaitable[None]]
Log = structlog.typing.FilteringBoundLogger


class Harness:
    """Runs one agent until a terminal state or an approval pause.

    `checkpoint` persists the state; it is awaited after a step is reserved and after
    it completes, never while a model or tool call is in flight.
    """

    def __init__(
        self,
        provider: Provider,
        fixtures: Fixtures,
        settings: Settings,
        *,
        checkpoint: Checkpoint | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.provider = provider
        self.fixtures = fixtures
        self.settings = settings
        self.checkpoint = checkpoint
        self.clock = clock
        self.sleep = sleep
        self.now = now

    async def run(self, state: AgentState) -> AgentState:
        budget = Budget(self.settings.max_execution_seconds, state.active_ms, self.clock)
        log: Log = logger.bind(run_id=state.id)
        log.info("run_started", provider=self.provider.name, objective_chars=len(state.objective))
        try:
            while state.status is RunStatus.RUNNING:
                reason = policy.limit_reached(state, self.settings.max_agent_steps, budget)
                if reason is not None:
                    state.finish(RunStatus.LIMIT_EXCEEDED, reason, self.now())
                    await self._save(state, budget)
                    break
                step = state.add_step(self.now())
                await self._save(state, budget)
                await self._step(state, step, budget, log.bind(step=step.ordinal))
                await self._save(state, budget)
        except Exception:
            log.exception("run_crashed")
            state.finish(RunStatus.FAILED, TerminationReason.INTERNAL_ERROR, self.now())
            await self._save(state, budget)
        log.info(
            "run_finished",
            status=state.status,
            termination_reason=state.termination_reason,
            steps=state.step_count,
            active_ms=state.active_ms,
        )
        return state

    async def _step(self, state: AgentState, step: ExecutionStep, budget: Budget, log: Log) -> None:
        started = self.clock()
        try:
            await self._decide_and_act(state, step, budget, log)
        finally:
            step.duration_ms = int((self.clock() - started) * 1000)

    async def _decide_and_act(
        self, state: AgentState, step: ExecutionStep, budget: Budget, log: Log
    ) -> None:
        try:
            reply = await self._ask_provider(state, step, budget, log)
        except BudgetExhausted:
            step.error_code = ErrorCode.TIME_LIMIT
            state.finish(RunStatus.LIMIT_EXCEEDED, TerminationReason.TIME_LIMIT, self.now())
            return
        except (RetriesExhausted, ProviderError) as exc:
            cause = exc.last_error if isinstance(exc, RetriesExhausted) else exc
            log.warning("provider_failed", error=str(cause))
            step.error_code = ErrorCode.LLM_UNAVAILABLE
            step.observation = error_observation(
                ErrorCode.LLM_UNAVAILABLE, scrub_secrets(str(cause))[:300]
            )
            state.finish(RunStatus.FAILED, TerminationReason.LLM_UNAVAILABLE, self.now())
            return
        except MalformedResponse as exc:
            step.decision = {"raw": "unparseable provider response"}
            self._reject(state, step, ErrorCode.INVALID_DECISION, str(exc), log)
            return

        step.call_id = reply.call_id
        step.input_tokens, step.output_tokens = reply.input_tokens, reply.output_tokens
        try:
            decision = parse_decision(reply.raw)
        except MalformedResponse as exc:
            step.decision = {"raw": preview(reply.raw)}
            self._reject(state, step, ErrorCode.INVALID_DECISION, str(exc), log)
            return
        step.decision = decision.model_dump(mode="json")

        if isinstance(decision, FinalDecision):
            log.info("decision_received", type="final")
            result = RunResult(answer=decision.answer, incident=None)
            state.finish(RunStatus.COMPLETED, TerminationReason.FINAL_ANSWER, self.now(), result)
            return

        try:
            spec = get_tool(decision.name)
            args = validate_arguments(spec, decision.arguments)
        except ToolCallError as exc:
            self._reject(state, step, exc.code, exc.message, log)
            return
        step.tool_name, step.arguments = spec.name, args.model_dump(mode="json")
        log.info("decision_received", type="tool_call", tool=spec.name)

        if spec.requires_approval:
            assert isinstance(args, IncidentDraft)
            self._pause_for_approval(state, step, args, log)
            return

        if policy.is_repeated_call(state, spec.name, step.arguments):
            log.warning("repeated_action_blocked", tool=spec.name)
            step.error_code = ErrorCode.REPEATED_ACTION
            state.finish(RunStatus.LIMIT_EXCEEDED, TerminationReason.REPEATED_ACTION, self.now())
            return

        try:
            result_ = await execute_tool(
                spec,
                args,
                self.fixtures,
                budget=budget,
                attempt_timeout=self.settings.tool_timeout_seconds,
                retries=self.settings.max_retries,
                sleep=self.sleep,
                on_attempt=self._attempt_logger(log, "tool_attempt", step, tool=spec.name),
            )
        except BudgetExhausted:
            step.error_code = ErrorCode.TIME_LIMIT
            state.finish(RunStatus.LIMIT_EXCEEDED, TerminationReason.TIME_LIMIT, self.now())
            return
        step.observation, step.error_code = result_.observation, result_.error_code
        step.tool_attempts = result_.attempts
        log.info("tool_result", tool=spec.name, error_code=result_.error_code)

    async def _ask_provider(
        self, state: AgentState, step: ExecutionStep, budget: Budget, log: Log
    ) -> ProviderReply:
        return await with_retries(
            lambda: self.provider.decide(state),
            attempt_timeout=self.settings.llm_timeout_seconds,
            retries=self.settings.max_retries,
            budget=budget,
            sleep=self.sleep,
            on_attempt=self._attempt_logger(log, "llm_attempt", step),
        )

    def _attempt_logger(
        self, log: Log, event: str, step: ExecutionStep, **fields: str
    ) -> AttemptHook:
        def hook(attempt: int, duration_ms: int, outcome: str) -> None:
            if event == "llm_attempt":
                step.llm_attempts = attempt
            log.info(event, attempt=attempt, duration_ms=duration_ms, outcome=outcome, **fields)

        return hook

    def _reject(
        self, state: AgentState, step: ExecutionStep, code: ErrorCode, message: str, log: Log
    ) -> None:
        """Record an invalid decision as feedback; a second one in a row fails the run."""
        log.warning("decision_rejected", error_code=code)
        step.error_code = code
        step.observation = error_observation(code, message)
        if policy.previous_decision_invalid(state):
            state.finish(RunStatus.FAILED, TerminationReason.INVALID_DECISIONS, self.now())

    def _pause_for_approval(
        self, state: AgentState, step: ExecutionStep, draft: IncidentDraft, log: Log
    ) -> None:
        now = self.now()
        state.approval = PendingApproval(
            id=new_id("apr"),
            step_id=step.id,
            payload=draft,
            created_at=now,
            expires_at=now + timedelta(seconds=self.settings.approval_ttl_seconds),
        )
        state.status = RunStatus.WAITING_APPROVAL
        state.updated_at = now
        log.info("approval_requested", approval_id=state.approval.id, severity=draft.severity)

    async def _save(self, state: AgentState, budget: Budget) -> None:
        state.active_ms = budget.spent_ms()
        if self.checkpoint is not None:
            await self.checkpoint(state)
