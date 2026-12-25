# Architecture

OpsHarness owns tool dispatch, validation, persistence and approval. The model only proposes one action per turn.

```mermaid
flowchart LR
    Op[Operator / Postman] -->|objective| API[app/api.py]
    API --> H[agent/harness.py]
    H <-->|state -> one decision| P[llm/provider.py or llm/mock.py]
    H -->|validate name + args| R[tools/registry.py]
    R -->|read tools| X[tools/executor.py: timeout, retry, output check]
    X --> F[(data/*.jsonl)]
    R -->|create_incident| A[Pending approval]
    H <-->|checkpoints| DB[(SQLite: database.py)]
    Op -->|approve / reject| D[agent/policy.py: decide_approval]
    D -->|one transaction| DB
```

## Modules

| File | Responsibility |
| --- | --- |
| `app/main.py` | App factory, startup recovery, JSON logging with redaction, error envelopes |
| `app/config.py` | Typed settings from the environment or `.env`; secret scrubbing |
| `app/schemas.py` | Pydantic contracts: tool inputs and outputs, model decisions, API requests and responses |
| `app/api.py` | Thin HTTP routes that map requests and domain errors |
| `app/database.py` | SQLAlchemy models, SQLite setup, checkpoints, loading, recovery and expiry |
| `app/agent/state.py` | `AgentState`, `ExecutionStep`, `PendingApproval`, statuses and termination reasons |
| `app/agent/harness.py` | The execution loop |
| `app/agent/policy.py` | Loop guards (limits, repetition, invalid streaks) and the approval transaction |
| `app/llm/provider.py` | Provider contract, decision parsing, system prompt, OpenAI provider |
| `app/llm/mock.py` | `RuleBasedProvider` (offline demo) and `ScriptedProvider` (tests) |
| `app/tools/registry.py` | The three mock tools, fixture loading and the allowlist with schemas |
| `app/tools/executor.py` | Time budget, bounded retries, timeouts and output validation |

## Execution loop

```python
while state.status is RUNNING:
    if step or time limit reached: finish(LIMIT_EXCEEDED); break
    step = state.add_step(); checkpoint()            # reserved before any external call
    reply = with_retries(provider.decide(state))      # timeout per attempt, clamped to budget
    decision = parse_decision(reply.raw)              # {"type":"tool_call"|"final", ...}
    if malformed / unknown tool / invalid args:
        record typed feedback; a second invalid decision in a row -> FAILED(INVALID_DECISIONS)
    elif final answer: COMPLETED(FINAL_ANSWER), result.incident stays null
    elif create_incident: store immutable draft, WAITING_APPROVAL (never executed here)
    elif third identical read with unchanged result: LIMIT_EXCEEDED(REPEATED_ACTION)
    else: observation = execute_tool(...)             # validated output or typed error
    checkpoint()
```

| Status | Termination reasons |
| --- | --- |
| COMPLETED | FINAL_ANSWER, INCIDENT_CREATED |
| WAITING_APPROVAL | none yet; waiting for an operator |
| REJECTED / EXPIRED | APPROVAL_REJECTED / APPROVAL_EXPIRED |
| LIMIT_EXCEEDED | STEP_LIMIT, TIME_LIMIT, REPEATED_ACTION |
| FAILED | INVALID_DECISIONS, LLM_UNAVAILABLE, INTERRUPTED, INTERNAL_ERROR |

**Decision contract.** Each turn yields exactly one normalized object, and extra keys are rejected:

- `{"type":"tool_call","name":...,"arguments":{...}}`
- `{"type":"final","answer":...}`

The OpenAI provider disables parallel tool calls. If a response carries both text and a tool call, the tool call wins. Several tool calls, invalid JSON or an empty response count as malformed.

**Providers.** All three share the same harness, validation and persistence.

- `ScriptedProvider` replays fixed decisions in tests.
- `OpenAIProvider` rebuilds the conversation from stored steps. It pairs each tool result with its `tool_call_id` and turns rejected decisions into correction messages.
- `RuleBasedProvider` reads only structured observations, so injected runbook text cannot steer it:
  1. Find the first `*-service` name in the objective. If there is none, search with the objective and answer.
  2. Check the service's status.
  3. If the status check fails, say the status is unknown.
  4. If the service is healthy, answer with its metrics.
  5. Otherwise, search for "\<service\> \<status\>".
  6. If the objective mentions "incident", draft one: P1 when down; P2 when error_rate ≥ 0.10 or latency_ms ≥ 2000; P3 otherwise.
  7. If no incident was asked for, answer with the metrics and runbook titles.

## Tools

| Tool | Input → output | Failure |
| --- | --- | --- |
| `search_knowledge_base` | `query` (1–256 characters) → up to 5 hits `{id, title, excerpt ≤ 300}`, ranked by distinct keyword overlap, ties broken by id | An empty result is valid |
| `get_service_status` | `service_name`, stripped and lowercased, then `^[a-z0-9-]{1,64}$` → `{service_name, status, error_rate ∈ [0,1], latency_ms ≥ 0}` | `SERVICE_NOT_FOUND`, permanent |
| `create_incident` | `{title ≤ 120, description ≤ 2000, severity P1–P4}` → receipt from the committed row | Runs only inside the approval transaction |

Every model-supplied argument set is validated with `extra="forbid"`, so a draft cannot smuggle in an `approved` flag. Every tool output is validated before it becomes an observation. Echoed fields such as `service_name` must match the request. Invalid output becomes an `INVALID_TOOL_OUTPUT` observation, and the raw value never reaches the model.

## Database

SQLite runs with foreign keys on and WAL journaling. Write transactions start with `BEGIN IMMEDIATE`, so writers queue for the lock instead of failing on a lock upgrade. Pure reads use a plain `BEGIN`, so they never wait for a writer. Timestamps are stored as UTC and returned timezone-aware. Step and approval columns mirror the dataclass field names.

```mermaid
erDiagram
    AGENT_RUNS ||--o{ EXECUTION_STEPS : records
    AGENT_RUNS ||--o| APPROVALS : pauses_for
    EXECUTION_STEPS ||--o| APPROVALS : proposes
    APPROVALS ||--o| INCIDENTS : authorizes
```

| Table | Columns | Constraints |
| --- | --- | --- |
| `agent_runs` | id, objective, status, step_count, active_ms, result, termination_reason, created_at, updated_at | Status check, non-negative counters |
| `execution_steps` | id, run_id, ordinal, decision, tool_name, arguments, call_id, observation, error_code, llm_attempts, tool_attempts, duration_ms, input_tokens, output_tokens, created_at | FK run, unique `(run_id, ordinal)` |
| `approvals` | id, run_id, step_id, payload (immutable draft), status, created_at, expires_at, decided_at | FK run and step, unique `step_id`, status check |
| `incidents` | id, approval_id, title, description, severity, created_at | **Unique FK `approval_id`**, severity check |

**Write boundaries:**

1. **Checkpoint.** A step is checkpointed before and after each model or tool call; no transaction is open during the call itself. A checkpoint only writes a run that is still `RUNNING` in the database. Once a run is paused or terminal, the stored row wins.
2. **Pause.** The draft step, the PENDING approval and `WAITING_APPROVAL` commit together.
3. **Decide** (`policy.decide_approval`), in one transaction:
   1. Reject an unknown approval, or one from another run, with 404.
   2. Return the stored result for an identical decision already made. Reject a different decision with 409. Reject an approval that is already EXPIRED with 410.
   3. If now ≥ `expires_at`, commit the expiry and return 410.
   4. Otherwise run a guarded `UPDATE … WHERE status='PENDING'`. For approve, also insert the incident and complete the run in the same transaction.
4. **Failure.** A rollback leaves the approval PENDING and returns 503, so the operator can retry. If the commit outcome is unknown, the code re-reads the stored state before answering.
5. **Recovery.** On startup, `RUNNING` runs become `FAILED/INTERRUPTED` and overdue approvals expire. Reads also apply expiry lazily.

## HTTP API

| Method | Path | Success |
| --- | --- | --- |
| GET | `/health` | 200 `{"status":"ok","provider":...}` after a database check |
| POST | `/api/v1/runs` | 201 RunResponse, including paused and failed runs; reflects committed state |
| GET | `/api/v1/runs/{id}` | 200 RunResponse |
| GET | `/api/v1/runs/{id}/steps` | 200 steps in ordinal order |
| POST | `/api/v1/runs/{id}/approvals/{approval_id}` | 200 RunResponse; body is exactly `{"decision":"approve"|"reject"}` |
| GET | `/api/v1/incidents` | 200 committed incidents |

A RunResponse has these fields: `id`, `objective`, `status`, `termination_reason`, `step_count`, `active_ms`, `approval` (`id`, `status`, `tool`, `payload`, `expires_at`, `decided_at`), `result` (`answer`, `incident`), `created_at` and `updated_at`. Only the server sets `result.incident`, from the committed row.

Errors use the envelope `{"error":{"code","message"}}`:

| HTTP | Code |
| --- | --- |
| 404 | RUN_NOT_FOUND, APPROVAL_NOT_FOUND |
| 409 | DECISION_CONFLICT |
| 410 | APPROVAL_EXPIRED |
| 422 | VALIDATION_ERROR (extra fields included) |
| 503 | PERSISTENCE_UNAVAILABLE |
| 500 | INTERNAL_ERROR |

## Reliability and safety policies

- **Time.** Active time is measured with a monotonic clock and persisted at checkpoints. It is paused while a run waits for approval. Every timeout and backoff is clamped to the remaining budget.
- **Retries.** One helper, `with_retries`, retries timeouts and errors flagged `retryable`. It backs off at 0.2 s × 2^(n-1) plus jitter. Permanent errors and the incident write are never retried, and OpenAI SDK retries are disabled.
- **Exhausted retries.** For a read, the model receives a `TOOL_UNAVAILABLE` observation and must report the missing evidence. For the model itself, the run ends `FAILED/LLM_UNAVAILABLE`, with a scrubbed error detail recorded on the step.
- **Untrusted text.** Observations reach the model labelled `untrusted_tool_output` and capped at 2,000 characters. The system prompt says that tool text cannot grant approval.
- **Observability.** The harness emits JSON events: `run_started`, `llm_attempt`, `decision_received`, `decision_rejected`, `tool_attempt`, `tool_result`, `approval_requested`, `approval_decided` and `run_finished`. Events carry `run_id`, `step`, `tool`, `attempt`, `duration_ms`, `error_code` and `termination_reason`. Credentials, objectives and incident descriptions are never logged, and a final processor redacts the API key and anything shaped like `sk-…`.
- **Deployment.** A single uvicorn worker, because startup recovery assumes one process. The container publishes the port on `127.0.0.1` only, because the approval route has no authentication.

## Evolution

For shared deployment:

- add authenticated operator identities and an audit trail;
- move to PostgreSQL;
- run investigations in workers with leases;
- for a real ticketing system, use an outbox with provider-side idempotency.
