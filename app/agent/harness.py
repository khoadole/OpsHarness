"""The agent loop: the provider proposes, the harness validates and executes."""

from collections.abc import Callable
from datetime import datetime, timedelta

import structlog

from app.agent.state import (
    AgentState,
    ApprovalStatus,
    ExecutionStep,
    PendingApproval,
    RunStatus,
    TerminationReason,
    new_id,
    utcnow,
)
from app.config import Settings
from app.llm.provider import MalformedResponse, Provider, parse_decision, preview
from app.schemas import ErrorCode, FinalDecision, IncidentDraft, RunResult
from app.tools.executor import error_observation, execute_tool
from app.tools.implementations import Fixtures
from app.tools.registry import ToolCallError, get_tool, validate_arguments

logger = structlog.get_logger("opsharness.harness")


class Harness:
    def __init__(
        self,
        provider: Provider,
        fixtures: Fixtures,
        settings: Settings,
        *,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self.provider = provider
        self.fixtures = fixtures
        self.settings = settings
        self.now = now

    async def run(self, state: AgentState) -> AgentState:
        while state.status is RunStatus.RUNNING:
            if state.step_count >= self.settings.max_agent_steps:
                state.finish(RunStatus.LIMIT_EXCEEDED, TerminationReason.STEP_LIMIT, self.now())
                break
            step = state.add_step(self.now())
            await self._step(state, step)
        return state

    async def _step(self, state: AgentState, step: ExecutionStep) -> None:
        reply = await self.provider.decide(state)
        step.llm_attempts, step.call_id = 1, reply.call_id
        step.input_tokens, step.output_tokens = reply.input_tokens, reply.output_tokens

        try:
            decision = parse_decision(reply.raw)
        except MalformedResponse as exc:
            step.decision = {"raw": preview(reply.raw)}
            self._reject(step, ErrorCode.INVALID_DECISION, str(exc))
            return
        step.decision = decision.model_dump(mode="json")

        if isinstance(decision, FinalDecision):
            result = RunResult(answer=decision.answer, incident=None)
            state.finish(RunStatus.COMPLETED, TerminationReason.FINAL_ANSWER, self.now(), result)
            return

        try:
            spec = get_tool(decision.name)
            args = validate_arguments(spec, decision.arguments)
        except ToolCallError as exc:
            self._reject(step, exc.code, exc.message)
            return
        step.tool_name, step.arguments = spec.name, args.model_dump(mode="json")

        if spec.requires_approval:
            assert isinstance(args, IncidentDraft)
            self._pause_for_approval(state, step, args)
            return

        result_ = await execute_tool(spec, args, self.fixtures)
        step.observation, step.error_code = result_.observation, result_.error_code
        step.tool_attempts = result_.attempts

    def _reject(self, step: ExecutionStep, code: ErrorCode, message: str) -> None:
        step.error_code = code
        step.observation = error_observation(code, message)

    def _pause_for_approval(
        self, state: AgentState, step: ExecutionStep, draft: IncidentDraft
    ) -> None:
        now = self.now()
        state.approval = PendingApproval(
            id=new_id("apr"),
            step_id=step.id,
            payload=draft,
            created_at=now,
            expires_at=now + timedelta(seconds=self.settings.approval_ttl_seconds),
            status=ApprovalStatus.PENDING,
        )
        state.status = RunStatus.WAITING_APPROVAL
        state.updated_at = now
