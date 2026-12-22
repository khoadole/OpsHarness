# Agent execution and state

Each run tracks its objective, status, step count, cumulative active milliseconds, last action fingerprint, repeated action count, final result and termination reason. A step is one model decision, including malformed responses. Transport retries consume active time and have a separate attempt cap.

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> RUNNING
    RUNNING --> WAITING_APPROVAL: Valid incident proposal
    WAITING_APPROVAL --> COMPLETED: Approved and committed
    WAITING_APPROVAL --> REJECTED: Denied
    WAITING_APPROVAL --> EXPIRED: Review deadline passed
    WAITING_APPROVAL --> FAILED: Commit failure recorded
    RUNNING --> COMPLETED: Final answer
    RUNNING --> FAILED: Unrecoverable error
    RUNNING --> LIMIT_EXCEEDED: Budget exhausted
```

## Decision contract

Accept exactly one normalized object per turn. Forbid extra keys, multiple calls and mixed answer/action objects.

```json
{"type":"tool_call","name":"get_service_status","arguments":{"service_name":"payment-service"}}
```

```json
{"type":"final","answer":"The payment service is degraded."}
```

## Loop pseudocode

```python
while run.status == RUNNING:
    require_remaining_time_and_steps(run)
    step = reserve_step(run)
    decision = request_and_parse(context(run), deadline=run.deadline)
    if decision.invalid:
        record_correction_or_fail(step)
        continue
    if decision.is_final:
        return finish_with_verified_write_status(run, decision)
    call = validate_registered_call(decision)
    enforce_repetition_limit(run, call)
    if call.name == "create_incident":
        return persist_draft_and_pause(run, step, call)
    result = execute_read_with_budget(call, run.deadline)
    persist_validated_result_or_typed_error(run, step, result)
```

Unknown tools and invalid arguments produce a bounded correction event without dispatch. The next model input includes the objective, policy, available schemas and ordered decisions with sanitized observations. Cap observation sizes and retain approval facts when trimming context. Never request or persist private model reasoning.

## Resume policy

An approval resumes the stored action directly. For this single-incident workflow the server generates the final receipt from the committed row, without another model turn. A rejection or expiry ends the run. A changed draft requires a new run. The server is authoritative for incident IDs and creation status.

See [transactions](04-database-design.md) and [budgets](07-safety-and-reliability.md).
