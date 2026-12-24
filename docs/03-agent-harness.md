# Agent execution and state

Each run stores its objective, status, step count, cumulative active milliseconds, structured result and termination reason. A step is one model decision, including malformed ones. Repeated actions and consecutive invalid decisions are derived from the most recent steps, not stored as counters. Transport retries consume active time and have a separate attempt cap.

```mermaid
stateDiagram-v2
    [*] --> RUNNING
    RUNNING --> COMPLETED: Final answer
    RUNNING --> WAITING_APPROVAL: Valid incident proposal
    RUNNING --> LIMIT_EXCEEDED: Step, time or repetition limit
    RUNNING --> FAILED: Unrecoverable error
    WAITING_APPROVAL --> COMPLETED: Approved and committed
    WAITING_APPROVAL --> REJECTED: Denied
    WAITING_APPROVAL --> EXPIRED: Review deadline passed
```

A failed approval commit changes nothing. The run stays WAITING_APPROVAL and the approval stays PENDING, so the operator can retry.

| Status | termination_reason |
| --- | --- |
| COMPLETED | FINAL_ANSWER, INCIDENT_CREATED |
| REJECTED | APPROVAL_REJECTED |
| EXPIRED | APPROVAL_EXPIRED |
| LIMIT_EXCEEDED | STEP_LIMIT, TIME_LIMIT, REPEATED_ACTION |
| FAILED | INVALID_DECISIONS, LLM_UNAVAILABLE, INTERRUPTED, INTERNAL_ERROR |

## Decision contract

Accept exactly one normalized object per turn. Forbid extra keys.

```json
{"type":"tool_call","name":"get_service_status","arguments":{"service_name":"payment-service"}}
```

```json
{"type":"final","answer":"The payment service is degraded."}
```

Providers normalize their output into this contract. The OpenAI adapter disables parallel tool calls. If a response carries text and one tool call, the tool call wins and the text is discarded. Several tool calls, unparseable arguments or an empty response count as a malformed decision.

## Providers

- **ScriptedProvider** returns a fixed list of decisions, one per turn, and records the context it received. Tests use it.
- **RuleBasedProvider** is the offline demo. It ignores instructions inside observations by construction:
  1. Take the first `<name>-service` token in the objective. If none, search the knowledge base with the objective, then answer with the matching titles.
  2. Without a status observation, call `get_service_status`.
  3. A status error such as SERVICE_NOT_FOUND or TOOL_UNAVAILABLE ends with an answer that the status is unknown.
  4. A healthy service ends with an answer that quotes the metrics.
  5. An unhealthy service without a search triggers `search_knowledge_base("<service> <status>")`.
  6. If the objective mentions "incident", propose `create_incident`. Severity is P1 for down, P2 for degraded with error_rate ≥ 0.10 or latency_ms ≥ 2000, otherwise P3.
  7. Otherwise answer with the metrics and runbook titles.

  The keyword check is naive. "Do not open an incident" still produces a proposal, which then waits for the operator.
- **OpenAIProvider** maps stored history to chat messages and normalizes the response.

## Loop pseudocode

```python
while True:
    if run.step_count >= max_steps: return finish(run, LIMIT_EXCEEDED, STEP_LIMIT)
    if budget.expired(): return finish(run, LIMIT_EXCEEDED, TIME_LIMIT)
    step = reserve_step(run)
    decision = await decide_with_retries(provider, context(run), budget)
    if decision is unavailable:
        return finish(run, FAILED, LLM_UNAVAILABLE)   # TIME_LIMIT if the budget ran out
    if decision is malformed, unknown tool or invalid arguments:
        record_error(step, code)
        if previous_step_was_invalid(run): return finish(run, FAILED, INVALID_DECISIONS)
        continue
    if decision.type == "final":
        return finish(run, COMPLETED, FINAL_ANSWER, answer=decision.answer)
    if decision.name == "create_incident":
        return persist_draft_and_pause(run, step, decision.arguments)
    if last_two_steps_repeat_unchanged(run, decision):
        return finish(run, LIMIT_EXCEEDED, REPEATED_ACTION)
    observation = await execute_read(decision, budget)
    record_observation(step, observation)
```

- An observation is either a validated tool result or a typed error `{"error":{"code":...,"message":...}}`.
- Exhausted read retries produce a TOOL_UNAVAILABLE observation. The run continues, and the model must report the missing evidence.
- Invalid tool output produces an INVALID_TOOL_OUTPUT observation. The raw output never enters the context. Neither error counts as an invalid decision.
- Repetition check: before dispatching a read, look at the two previous steps. If both called the same tool with identical canonical arguments and received identical observations, stop. The step cap catches alternating loops.
- The model input includes the objective, policy, tool schemas and ordered decisions with sanitized observations. Cap each serialized observation and mark it as untrusted data. Never request or persist private model reasoning.

## Structured result

```json
{"answer":"payment-service is degraded: 15% errors, 3500 ms latency.","incident":null}
```

The server fills `incident` from the committed row, never from model text. A final answer that claims an incident leaves `incident` null.

## Resume policy

An approval commits the stored draft directly. The server writes the receipt and answer from the committed row, with no further model turn. A rejection or expiry ends the run. A changed draft requires a new run.

See [transactions](04-database-design.md) and [budgets](07-safety-and-reliability.md).
