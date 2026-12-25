# OpsHarness

OpsHarness is an agent harness for an operations assistant, built with FastAPI. A model investigates service issues with three tools: runbook search, service status and incident drafting. The harness owns everything else:

- validating each proposed action,
- executing reads with timeouts and retries,
- enforcing step, time and repetition limits,
- persisting the full execution history,
- pausing for a human before any incident is created.

The agent loop is plain Python. There is no agent framework.

It runs fully offline by default with a deterministic rule-based provider, so you can clone, test and exercise the whole approval flow without an API key. Set `LLM_PROVIDER=openai` to drive the same harness with OpenAI tool calling.

## Start here

| You want to | Go to |
| --- | --- |
| Run it and try the approval flow | [Quick start](#quick-start), then import the [Postman collection](postman/OpsHarness.postman_collection.json) |
| Read the design and results (2–3 pages) | [Technical report](docs/report.md): approach, technology stack, database design, environment variables, test results, limitations and future work |
| Inspect the mock dataset | [Dataset card](data/README.md) |
| See how a real model behaves | [Live OpenAI evaluation](docs/live-evaluation.md) |

## Quick start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run uvicorn app.main:create_app --factory --port 8000
```

In another terminal:

```bash
# Healthy service: completes with an answer and no incident
curl -s -X POST localhost:8000/api/v1/runs -H 'content-type: application/json' \
  -d '{"objective":"Check inventory-service."}'

# Degraded service: pauses with a P2 incident draft
curl -s -X POST localhost:8000/api/v1/runs -H 'content-type: application/json' \
  -d '{"objective":"Check payment-service and open an incident if it is unhealthy."}'
# -> {"id":"run_…","status":"WAITING_APPROVAL","approval":{"id":"apr_…","payload":{…}}, …}

curl -s localhost:8000/api/v1/runs/<run_id>/steps          # execution history
curl -s -X POST localhost:8000/api/v1/runs/<run_id>/approvals/<approval_id> \
  -H 'content-type: application/json' -d '{"decision":"approve"}'   # or "reject"
curl -s localhost:8000/api/v1/incidents                     # committed incidents
```

Interactive API docs are served at <http://localhost:8000/docs>. The Postman collection in `postman/OpsHarness.postman_collection.json` scripts the same walkthrough with assertions:

1. Health check.
2. A healthy run.
3. A degraded run.
4. Run retrieval and execution history.
5. Approval, then an idempotent replay.
6. Rejection, then a refused approval.
7. Incident counts after each decision.

### Docker

```bash
docker compose up --build          # http://127.0.0.1:8000, SQLite in the opsharness-data volume
docker compose down                # add -v to delete the database volume
```

The port is published on 127.0.0.1 only, because the approval route has no authentication. The container runs one uvicorn worker. Startup recovery and SQLite locking assume a single process.

### OpenAI mode

```bash
cp .env.example .env               # then set OPENAI_API_KEY=... and LLM_PROVIDER=openai
uv run uvicorn app.main:create_app --factory --port 8000
```

`OPENAI_MODEL` defaults to `gpt-5.4-mini`, which was verified with live tool calling. Any chat-completions model with function calling that your key can access should work. The opt-in live checks make real, paid API calls:

```bash
OPENAI_LIVE_TEST=1 uv run pytest -q -m live -s   # one-scenario smoke test
uv run python -m scripts.live_eval               # 9 scenarios x 3 trials, never approves
```

Observed live results are in the [live evaluation](docs/live-evaluation.md).

## Tests and quality checks

```bash
uv run pytest -q                   # offline: no network, no API key
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app tests              # strict mode
```

The suite uses temporary SQLite files, a scripted provider, fake clocks and a fake OpenAI client. A fixture blocks every network connection and DNS lookup, so an accidental real API call fails the test. CI (`.github/workflows/ci.yml`) runs the same commands and builds the image.

## How it works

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
    A --> DB
    Op -->|approve / reject| D[Approval policy]
    D -->|one transaction| DB
```

1. **Propose.** The provider sees the objective and prior observations, and returns exactly one decision: a tool call or a final answer. A malformed response becomes typed feedback for one correction turn. A second invalid decision in a row fails the run.
2. **Validate.** The registry is an explicit allowlist of three tools with strict Pydantic input and output models. Unknown names and invalid arguments are rejected without dispatch.
3. **Execute.** Read tools run under a per-attempt timeout, with bounded exponential backoff for transient errors only. Their output is validated before it becomes an observation. Exhausted retries produce a `TOOL_UNAVAILABLE` observation, never an invented result.
4. **Stop.** The loop ends with a final answer, an approval pause or a limit: 10 steps, 120 s of active time, or a third identical read. Every terminal state records a `termination_reason`.
5. **Approve.** `create_incident` has no handler the loop can call. A valid proposal is stored as an immutable draft and the run pauses in `WAITING_APPROVAL`. A separate operator request then claims the PENDING approval with a guarded update, inserts the incident and completes the run, all in one SQLite `BEGIN IMMEDIATE` transaction. The unique `approval_id` makes a duplicate incident impossible. An identical replay returns the original receipt, and a conflicting decision returns 409.

## Project layout

```
app/
├── main.py                 app factory, startup recovery, JSON logging, error envelopes
├── config.py               settings from environment / .env
├── schemas.py              Pydantic contracts: tools, decisions, API
├── database.py             SQLAlchemy models, SQLite setup, checkpoints, recovery
├── api/runs.py             run, step, incident and health routes
├── api/approvals.py        operator decision route
├── agent/harness.py        the execution loop
├── agent/state.py          AgentState, ExecutionStep, statuses, termination reasons
├── agent/policy.py         loop guards and the approval transaction
├── agent/prompts.py        system prompt, untrusted-observation formatting
├── llm/provider.py         provider contract, decision parsing, OpenAI provider
├── llm/mock.py             RuleBasedProvider (demo) and ScriptedProvider (tests)
├── tools/registry.py       allowlist of tools and their schemas
├── tools/executor.py       budget, retries, timeouts, output validation
└── tools/implementations.py  mock tools and the incident write
data/                       synthetic JSONL fixtures + Hugging Face dataset card
docs/                       design specifications and the technical report
postman/                    importable Postman collection
scripts/live_eval.py        opt-in live OpenAI evaluation with deterministic graders (paid)
tests/                      offline test suite
```

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `mock` | `mock` (rule-based, offline) or `openai` |
| `OPENAI_API_KEY` | unset | Required only for `openai`; never logged |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Live model name |
| `DATABASE_URL` | `sqlite:///./agent.db` | SQLite database |
| `DATA_DIR` | `data` | Fixture directory |
| `MAX_AGENT_STEPS` | `10` | Model decisions per run |
| `MAX_EXECUTION_SECONDS` | `120` | Cumulative active time per run (paused while awaiting approval) |
| `TOOL_TIMEOUT_SECONDS` | `5` | Per-attempt read tool timeout |
| `LLM_TIMEOUT_SECONDS` | `30` | Per-attempt model timeout |
| `MAX_RETRIES` | `2` | Extra attempts for transient tool or model errors |
| `APPROVAL_TTL_SECONDS` | `3600` | Time an operator has to decide |
| `LOG_LEVEL` | `INFO` | Structured log level |

## Design decisions and trade-offs

- **Custom loop, no framework.** `app/agent/harness.py` is under 250 lines. Every place a limit or policy applies is visible and tested.
- **Approval lives in the application layer.** The model can only propose an incident. The approval request body accepts exactly one field (`decision`), so a payload can never be replaced, and the incident is built from the stored draft.
- **Synchronous requests, durable pause.** `POST /runs` runs until it finishes or pauses. Review then happens across requests and restarts, and no connection stays open while a human decides.
- **SQLite with explicit locking.** WAL, a busy timeout and `BEGIN IMMEDIATE` serialize writers. Constraints carry the safety guarantees: one incident per approval, one ordinal per step.
- **Async harness, short sync transactions.** Model and tool calls are awaited with timeouts. Database work runs in a worker thread, and no transaction spans an external call.
- **Retries in one place.** The OpenAI SDK's own retries are disabled. The harness's helper is clamped to the remaining time budget and never retries permanent errors or the incident write.
- **Retrieved text is data.** Observations are passed to the model labelled `untrusted_tool_output` and capped at 2,000 characters. The rule-based provider reads only structured fields, so the adversarial runbook in the dataset cannot steer it.

## Limitations

- No authentication. Approval IDs identify records but do not prove who decided. Bind to localhost only.
- Single process only. `POST /runs` blocks for the whole investigation, and with the OpenAI provider that can take tens of seconds. A crash or cancelled request mid-run leaves the run `RUNNING` until the next startup marks it `INTERRUPTED`. Runs are not resumed automatically.
- Incidents are deduplicated per approval, not per outage. Two runs about the same failure can create two incidents if both are approved.
- Search is keyword overlap over a dozen runbooks. The mock tools read static snapshots.
- The rule-based provider is a demo heuristic. It finds the first `*-service` token and treats the word "incident" as a request to draft one. Its draft lists the titles of retrieved runbooks that mention the service. That list can include the adversarial `kb-012`, which the operator sees before deciding. Its text never changes what the provider does.
- Live OpenAI behavior is checked only by an opt-in smoke test and a small live evaluation (9 scenarios × 3 trials: pass^1 25/27, pass^3 7/9). Neither is part of the offline suite, and neither is a benchmark.

## Future improvements

- Operator authentication with an audit trail of authenticated decisions.
- Background workers with leases, so runs survive restarts and `POST /runs` returns immediately.
- PostgreSQL, plus an outbox with provider-side idempotency for a real ticketing system.
- OpenTelemetry traces and metrics exported from the existing structured events.
- An evaluation runner that scores live models against `data/scenarios.jsonl`.

## Documentation

- [Technical report](docs/report.md)
- [Live OpenAI evaluation](docs/live-evaluation.md)
- [Requirements](docs/01-requirements.md)
- [Architecture](docs/02-system-architecture.md)
- [Agent harness](docs/03-agent-harness.md)
- [Database](docs/04-database-design.md)
- [API](docs/05-api-specification.md)
- [Tools and dataset](docs/06-tools-and-dataset.md)
- [Safety and reliability](docs/07-safety-and-reliability.md)
- [Test strategy](docs/08-testing-strategy.md)
- [Implementation plan](docs/09-implementation-plan.md)
- [Dataset card](data/README.md)
