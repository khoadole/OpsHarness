# OpsHarness technical report

## Summary

OpsHarness is a FastAPI service that runs a hand-written agent loop for an operations assistant. A provider proposes one action per turn, and the harness does the rest:

- validates the action against an explicit tool allowlist and strict Pydantic schemas,
- executes read tools with timeouts and bounded retries,
- validates their output,
- persists every step to SQLite.

`create_incident` can only be proposed. The run pauses with an immutable draft, and a separate operator request creates the incident in the same database transaction that records the approval.

Three providers share the harness:

| Provider | Used for |
| --- | --- |
| RuleBasedProvider | Offline default, Postman demo |
| ScriptedProvider | Tests |
| OpenAIProvider | Live mode, through Chat Completions tool calling |

## Architecture

```
HTTP (app/api) ──> Harness (app/agent/harness.py) ──> Provider (app/llm)
                     │  validate: registry (app/tools/registry.py)
                     │  execute:  executor (app/tools/executor.py) ──> mock tools (JSONL)
                     │  guards:   policy (app/agent/policy.py)
                     └─ checkpoints ──> SQLite (app/database.py)
Operator decision (app/api/approvals.py) ──> policy.decide_approval ──> one SQLite transaction
```

The [architecture](02-system-architecture.md), [harness](03-agent-harness.md), [database](04-database-design.md) and [API](05-api-specification.md) documents give the details.

## Key decisions

| Decision | Reason | Trade-off |
| --- | --- | --- |
| Custom loop instead of a framework | Every limit and policy check is explicit and testable | More code to own |
| Provider returns a raw decision; the harness parses it | One validation path for scripted, rule-based and OpenAI output | Providers must normalize to a small contract |
| `create_incident` has no dispatchable handler | Approval cannot be bypassed through the loop or the registry | Approval resumes without another model turn |
| Incident insert and approval update share one `BEGIN IMMEDIATE` transaction | Exactly-once creation; replay returns the stored receipt | Does not extend to an external ticketing system without an outbox |
| Rollback keeps the approval PENDING (503); an uncertain commit is re-read | A transient database error never strands or duplicates a decision | The operator retries manually |
| Repetition and invalid streaks derived from recent steps | No counters that can drift from history | Looks back only two steps |
| One retry helper, SDK retries disabled | Retries are clamped to the time budget and counted once | Backoff constants are code, not configuration |
| SQLite, synchronous SQLAlchemy, single worker | Zero-setup reproducibility | No horizontal scaling; `POST /runs` blocks until pause or completion |

## Verification performed

All results below were observed on 2026-12-25 on the development machine.

| Check | Result |
| --- | --- |
| `uv sync --locked` in a fresh clone | Installed from the lockfile |
| `uv run pytest -q` | 175 passed, 1 skipped (the opt-in live OpenAI test), about 3.2–3.7 s |
| `uv run ruff check app tests` and `ruff format --check app tests` | Clean |
| `uv run mypy app tests` (strict) | No issues in 34 files |
| Manual run with uvicorn (mock mode) | See below |
| Postman collection with `newman` 6 against uvicorn and against the container | 14 requests, 25 assertions, 0 failures each time |
| `docker compose up --build` | Healthy, runs as a non-root user, listens on 127.0.0.1:8000 only, data survives `docker compose restart` |

The manual run checked these cases:

- A healthy service completed with no incident.
- A degraded service paused with a P2 draft, and the incident list stayed empty.
- Approval created one incident, and a replay returned the same incident ID.
- A rejection returned REJECTED. A later approval got 409, and a body with a payload got 422.
- Restart recovery: a pending approval was still approvable after a restart, and a run left RUNNING was marked FAILED with reason INTERRUPTED.

**Not verified:**

- No live OpenAI call has been made. That path is covered only by tests with a fake client.
- The GitHub Actions workflow has not run, because nothing has been pushed.
- The dataset has not been published.

## Failure handling at a glance

| Failure | Behavior |
| --- | --- |
| Malformed model output, unknown tool, invalid arguments | Typed feedback and one correction turn; a second in a row ends FAILED (INVALID_DECISIONS) |
| Tool timeout or transient error | Up to 3 attempts with backoff; then a TOOL_UNAVAILABLE observation |
| Permanent tool error (unknown service) | One attempt; typed observation |
| Invalid tool output | INVALID_TOOL_OUTPUT observation; the raw output never reaches the model |
| Model transport error or rate limit | Up to 3 attempts; then FAILED (LLM_UNAVAILABLE) |
| Step cap, time budget, identical repeated read | LIMIT_EXCEEDED with STEP_LIMIT, TIME_LIMIT or REPEATED_ACTION |
| Crash mid-run | Marked FAILED (INTERRUPTED) at next startup |
| Concurrent or repeated approvals | One incident; identical replays return it; conflicting decisions return 409 |
| Approval after its deadline | 410 and run EXPIRED |

## Limitations

- There is no authentication, so the demo is bound to localhost.
- The service supports one process. Runs block their HTTP request and are not resumed after a crash.
- Incidents are deduplicated per approval, not per outage.
- Keyword search runs over twelve synthetic runbooks, and the rule-based provider is a demo heuristic.
- Free-text answers from a live model cannot be verified. Only the structured result (`incident`) is server-authoritative.

## Future improvements

- Authenticated operators and an audit log.
- Background workers with leases, and asynchronous run creation.
- PostgreSQL, plus an outbox for external ticketing.
- OpenTelemetry export.
- A scenario-based evaluation runner for live models.
