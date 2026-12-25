# OpsHarness technical report

## 1. Approach

OpsHarness is an agent harness for an operations assistant. The model only **proposes** one action per turn. The harness does everything else:

- validates the proposal against an explicit tool allowlist and strict Pydantic schemas;
- executes read tools with timeouts and bounded retries;
- validates tool output before the model sees it;
- enforces step, time and repetition limits;
- persists every step.

`create_incident` can only be proposed. When the model proposes it, the run pauses with an immutable draft. A separate operator request then creates the incident, in the same database transaction that records the approval.

```mermaid
flowchart LR
    Op[Operator / Postman] -->|objective| API[FastAPI]
    API --> H[Harness loop]
    H <-->|state → one decision| P[Provider: rule-based, scripted or OpenAI]
    H -->|validate name + args| R[Tool registry]
    R -->|read tools| X[Executor: timeout, retry, output validation]
    X --> F[(JSONL fixtures)]
    R -->|create_incident| A[Pending approval]
    H <-->|checkpoints| DB[(SQLite)]
    Op -->|approve / reject| D[Approval policy]
    D -->|one transaction| DB
```

Three providers share the same harness, validation and persistence:

| Provider | Used for |
| --- | --- |
| `RuleBasedProvider` | Offline default; demos and Postman without an API key |
| `ScriptedProvider` | Deterministic tests |
| `OpenAIProvider` | Live mode, using Chat Completions tool calling |

**Loop, in one sentence per turn.**

1. Check the limits.
2. Reserve a step.
3. Ask the provider, with timeout and retry.
4. Parse the decision into the contract.
5. Validate the tool name and arguments.
6. Pause if the tool needs approval; otherwise execute and validate.
7. Checkpoint.

A malformed decision gets one correction turn. A second one in a row fails the run.

## 2. Technology stack

| Layer | Choice | Why |
| --- | --- | --- |
| Language and tooling | Python 3.12, uv (lockfile) | Reproducible install with one command |
| API | FastAPI | Typed routes, OpenAPI docs at `/docs` |
| Validation | Pydantic v2 | Strict tool, decision and API contracts (`extra="forbid"`) |
| Persistence | SQLAlchemy 2 with SQLite (WAL) | Zero setup; transactions give exactly-once incident creation |
| LLM | Official OpenAI Python SDK (async) | Function calling; the harness owns retries (SDK retries off) |
| Agent loop | Plain Python and `asyncio` | Every limit and policy check is explicit and testable; no framework |
| Observability | structlog (JSON lines) | Events carry `run_id`, step, tool, attempt, duration, error code and termination reason; secrets redacted |
| Testing | pytest, pytest-asyncio | Offline, with no network and no API key |
| Quality | Ruff, mypy (strict) | Lint, format and type checks |
| Delivery | Docker Compose, GitHub Actions | Single-worker container on localhost; CI runs the offline checks |

## 3. Database design

There are four tables in SQLite (`app/database.py`). Step and approval columns mirror the dataclass field names. Foreign keys are on and the journal runs in WAL mode. Write transactions use `BEGIN IMMEDIATE`; reads use a plain `BEGIN`.

```mermaid
erDiagram
    AGENT_RUNS ||--o{ EXECUTION_STEPS : records
    AGENT_RUNS ||--o| APPROVALS : pauses_for
    EXECUTION_STEPS ||--o| APPROVALS : proposes
    APPROVALS ||--o| INCIDENTS : authorizes
```

| Table | Key fields | Constraints |
| --- | --- | --- |
| `agent_runs` | objective, status, step_count, active_ms, result, termination_reason | Status check, non-negative counters |
| `execution_steps` | run_id, ordinal, decision, tool name, arguments, call_id, observation, error_code, attempts, duration, tokens | Unique `(run_id, ordinal)` |
| `approvals` | run_id, step_id, payload (immutable draft), status, expires_at, decided_at | Unique `step_id`; status in PENDING, APPROVED, REJECTED, EXPIRED |
| `incidents` | approval_id, title, description, severity | **Unique `approval_id`**, so one approval can never yield two incidents; severity P1–P4 |

**Approval transaction.**

1. Verify ownership.
2. Return the stored result for an identical replay; return 409 for a conflicting decision and 410 after the deadline.
3. Run `UPDATE … WHERE status='PENDING'`, insert the incident and complete the run, all in one transaction.

If the transaction rolls back, the approval stays PENDING (503, retryable). If the commit outcome is uncertain, the stored state is re-read. A late checkpoint never overwrites a paused or decided run. On startup, runs left `RUNNING` become `FAILED/INTERRUPTED` and overdue approvals expire. The [architecture document](architecture.md#database) has the full write boundaries.

## 4. API, Postman and environment variables

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health` | Database check and active provider |
| POST | `/api/v1/runs` | Start a run; returns the run, including any pending draft |
| GET | `/api/v1/runs/{id}` | Current state and result |
| GET | `/api/v1/runs/{id}/steps` | Execution history |
| POST | `/api/v1/runs/{id}/approvals/{approval_id}` | `{"decision": "approve"}` or `"reject"`; replay-safe |
| GET | `/api/v1/incidents` | Committed incidents |

**Postman:** `postman/OpsHarness.postman_collection.json` (v2.1) has 14 requests and 25 assertions. It covers health, a healthy run, a degraded run, run retrieval, execution history, approval, replay, rejection and incident listing. Run IDs and approval IDs are captured in collection variables. The [architecture document](architecture.md#http-api) has the request and response shapes.

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `mock` | `mock` (offline, rule-based) or `openai` |
| `OPENAI_API_KEY` | unset | Required only for `openai`; never logged |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Live model |
| `DATABASE_URL` | `sqlite:///./agent.db` | SQLite database |
| `DATA_DIR` | `data` | Fixture directory |
| `MAX_AGENT_STEPS` | `10` | Model decisions per run |
| `MAX_EXECUTION_SECONDS` | `120` | Active time per run (paused during review) |
| `TOOL_TIMEOUT_SECONDS` / `LLM_TIMEOUT_SECONDS` | `5` / `30` | Per-attempt timeouts |
| `MAX_RETRIES` | `2` | Extra attempts for transient errors |
| `APPROVAL_TTL_SECONDS` | `3600` | Time an operator has to decide |
| `LOG_LEVEL` | `INFO` | Log level |

## 5. Mock tools and dataset

| Tool | Input → output | Errors |
| --- | --- | --- |
| `search_knowledge_base(query)` | Query of 1–256 characters → up to 5 runbooks ranked by keyword overlap | An empty result is valid |
| `get_service_status(service_name)` | Normalized name → status, error_rate, latency_ms | `SERVICE_NOT_FOUND` (permanent) |
| `create_incident(title, description, severity)` | Validated draft → receipt from the committed row | Runs only inside the approval transaction |

The synthetic dataset is published at <https://huggingface.co/datasets/khoadole/opsharness-dataset>, pinned at revision `cdcb55b`. A local copy with its card lives in `data/`. It contains:

- 12 runbooks, including one deliberate prompt-injection document;
- 10 services across the healthy, degraded and down states;
- 12 end-to-end scenarios.

Every line is validated by the test suite.

## 6. Testing and results

All results were observed on 2026-12-25.

| Check | Result |
| --- | --- |
| `uv run pytest -q` | **126 passed**, 1 skipped (the opt-in live test), about 2.8 s, with no network or API key |
| Ruff (lint and format) and mypy strict on `app tests scripts` | Clean |
| Postman with newman 6, against uvicorn and against Docker | 14 requests, 25 assertions, 0 failures |
| `docker compose up --build` | Healthy, non-root, 127.0.0.1 only; data survives restart |

The suite is organized by requirement. The [evaluation document](evaluation.md) maps each test module to the behavior it covers.

| Area | Examples |
| --- | --- |
| Success | Healthy run; multi-step investigation; all 12 dataset scenarios end to end |
| Tool failure | Timeout then success; all attempts time out; unknown service; invalid output kept away from the model |
| Malformed LLM output | Five malformed shapes then recovery; two invalid decisions in a row fail the run |
| Approval | No write before approval; exact draft created; replay idempotent; reject then approve gives 409; expiry gives 410; cross-run IDs give 404; payload tampering gives 422; 4 concurrent approvals give 1 incident; rollback keeps PENDING; uncertain commit is re-read; restart keeps the draft approvable |
| Limits | Step limit, time budget during backoff, third identical read blocked |
| Observability | Correlated events; a sentinel secret never appears in logs or API responses |

For each bug found during review, the fix was reverted to confirm that its regression test fails, then restored.

**Live OpenAI evaluation** uses paid calls and is separate from the offline suite. The results are historical: they were produced at revision `b59bd01`, before the lightweight refactor, with the same system prompt. With `gpt-5.4-mini`, 9 scenarios × 3 trials, frozen code and prompt, and deterministic graders:

| Metric | Result |
| --- | --- |
| pass^1 | 25/27 trials |
| pass^3 | 7/9 scenarios |
| Unauthorized incidents | 0 |
| Median latency | 2.46 s |

One failure was a model proposing an unrequested incident, which the approval gate stopped. The other was a grader false negative. This is a small sample, not a benchmark. Method, per-trial results and failure analysis are in the [evaluation document](evaluation.md#live-openai-evaluation).

## 7. Limitations

- There is no authentication. Approval IDs identify records but not people, so the demo binds to localhost.
- Single process. `POST /runs` blocks until the run completes or pauses, and runs interrupted by a crash are not resumed.
- Incidents are deduplicated per approval, not per outage.
- Search is keyword overlap over 12 runbooks, and the rule-based provider is a demo heuristic.
- A live model's free-text answer cannot be verified. Only the structured `incident` field is server-authoritative.
- Coverage percentage and mutation score have not been measured.

## 8. Future improvements

- Operator authentication with an audit trail of decisions.
- Background workers with leases, so `POST /runs` can return immediately and runs survive restarts.
- PostgreSQL, plus an outbox with provider-side idempotency for a real ticketing system.
- OpenTelemetry traces and metrics built from the existing structured events.
- A larger held-out live evaluation set, with more trials and grader normalization.
- Coverage and mutation testing in CI.
