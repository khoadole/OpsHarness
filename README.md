# OpsHarness

OpsHarness is an agent harness for an operations assistant, built with FastAPI. A model investigates service issues with three mock tools: runbook search, service status and incident drafting. The harness owns everything else:

- validating each proposed action;
- executing reads with timeouts and bounded retries;
- enforcing step, time and repetition limits;
- persisting the full execution history in SQLite;
- pausing for a human before any incident is created.

The agent loop is plain Python, with no agent framework. It runs fully offline by default with a deterministic rule-based provider, so you can clone, test and try the approval flow without an API key. Set `LLM_PROVIDER=openai` to drive the same harness with OpenAI tool calling.

| You want to | Go to |
| --- | --- |
| Run it and try the approval flow | [Quick start](#quick-start) and [Postman](#postman) |
| Read the design and results (2–3 pages) | [Technical report](docs/report.md) |
| See components, database and API in detail | [Architecture](docs/architecture.md) |
| See how it is tested, offline and with a real model | [Evaluation](docs/evaluation.md) |
| Inspect the mock dataset | [Hugging Face dataset](https://huggingface.co/datasets/khoadole/opsharness-dataset) and its [card](data/README.md) |

## Quick start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --locked
uv run uvicorn app.main:create_app --factory --port 8000
```

Interactive API docs are served at <http://localhost:8000/docs>.

**Docker** (single worker, published on 127.0.0.1 only):

```bash
docker compose up --build          # SQLite lives in the opsharness-data volume
docker compose down                # add -v to delete the database
```

**OpenAI mode:**

```bash
cp .env.example .env               # set LLM_PROVIDER=openai and OPENAI_API_KEY=...
uv run uvicorn app.main:create_app --factory --port 8000
```

## Example workflow

```bash
# Healthy service: completes with an answer and no incident
curl -s -X POST localhost:8000/api/v1/runs -H 'content-type: application/json' \
  -d '{"objective":"Check inventory-service."}'

# Degraded service: checks status, searches runbooks, then pauses with a P2 draft
curl -s -X POST localhost:8000/api/v1/runs -H 'content-type: application/json' \
  -d '{"objective":"Check payment-service and open an incident if it is unhealthy."}'
# -> {"id":"run_…","status":"WAITING_APPROVAL","approval":{"id":"apr_…","payload":{…}}, …}

curl -s localhost:8000/api/v1/runs/<run_id>/steps          # execution history
curl -s localhost:8000/api/v1/incidents                     # still empty: nothing approved yet
curl -s -X POST localhost:8000/api/v1/runs/<run_id>/approvals/<approval_id> \
  -H 'content-type: application/json' -d '{"decision":"approve"}'   # or "reject"
```

Approving creates exactly one incident from the stored draft. Replaying the same approval returns the same incident, a conflicting decision returns 409, and an expired draft returns 410.

## Architecture overview

```mermaid
flowchart LR
    Op[Operator / Postman] -->|objective| API[FastAPI]
    API --> H[Harness loop]
    H <-->|state -> one decision| P[Provider: rule-based, scripted or OpenAI]
    H -->|validate name + args| R[Tool registry]
    R -->|read tools| X[Executor: timeout, retry, output validation]
    R -->|create_incident| A[Pending approval]
    H <-->|checkpoints| DB[(SQLite)]
    Op -->|approve / reject| D[Approval policy]
    D -->|one transaction| DB
```

```
app/
├── main.py              app factory, startup recovery, JSON logging, error envelopes
├── config.py            settings from environment / .env
├── schemas.py           Pydantic contracts: tools, decisions, API
├── database.py          SQLAlchemy models, SQLite setup, checkpoints, recovery
├── api.py               HTTP routes
├── agent/harness.py     the execution loop
├── agent/state.py       AgentState, ExecutionStep, statuses, termination reasons
├── agent/policy.py      loop guards and the approval transaction
├── llm/provider.py      provider contract, system prompt, OpenAI provider
├── llm/mock.py          RuleBasedProvider (demo) and ScriptedProvider (tests)
├── tools/registry.py    the three mock tools and the allowlist
└── tools/executor.py    time budget, retries, timeouts, output validation
data/        synthetic JSONL fixtures and the Hugging Face dataset card
docs/        report.md, architecture.md, evaluation.md
postman/     importable Postman collection
scripts/     opt-in live OpenAI evaluation
tests/       offline test suite
```

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_PROVIDER` | `mock` | `mock` (rule-based, offline) or `openai` |
| `OPENAI_API_KEY` | unset | Required only for `openai`; never logged |
| `OPENAI_MODEL` | `gpt-5.4-mini` | Live model with tool calling |
| `DATABASE_URL` | `sqlite:///./agent.db` | SQLite database |
| `DATA_DIR` | `data` | Fixture directory |
| `MAX_AGENT_STEPS` | `10` | Model decisions per run |
| `MAX_EXECUTION_SECONDS` | `120` | Active time per run (paused while awaiting approval) |
| `TOOL_TIMEOUT_SECONDS` | `5` | Per-attempt tool timeout |
| `LLM_TIMEOUT_SECONDS` | `30` | Per-attempt model timeout |
| `MAX_RETRIES` | `2` | Extra attempts for transient errors |
| `APPROVAL_TTL_SECONDS` | `3600` | Time an operator has to decide |
| `LOG_LEVEL` | `INFO` | Structured log level |

## Testing

```bash
uv run pytest -q                            # offline: no network, no API key
uv run ruff check app tests scripts
uv run ruff format --check app tests scripts
uv run mypy app tests scripts               # strict mode
```

The suite uses temporary SQLite files, scripted providers, fake clocks and a fake OpenAI client. A fixture blocks every socket connection and DNS lookup, so an accidental real API call fails the run. CI runs the same checks and builds the Docker image.

The optional live checks make real, paid OpenAI calls:

```bash
OPENAI_LIVE_TEST=1 uv run pytest -q -m live -s   # one-scenario smoke test
uv run python -m scripts.live_eval               # 9 scenarios x 3 trials; never approves
```

## Postman

Import `postman/OpsHarness.postman_collection.json`. Its `base_url` collection variable defaults to `http://localhost:8000`. Start the server in mock mode and run the 14 requests in order with the Collection Runner, or run `npx newman run postman/OpsHarness.postman_collection.json`. The collection covers:

- the health check;
- a healthy and a degraded investigation;
- run retrieval and execution history;
- approval, then an idempotent replay;
- rejection, then a refused approval;
- incident counts after each decision.

Run IDs and approval IDs are saved in collection variables.

## Dataset

`data/` holds the synthetic fixtures used by the mock tools and tests:

- 12 runbooks, one of them a deliberate prompt-injection document;
- 10 services across the healthy, degraded and down states;
- 12 end-to-end scenarios.

**Published dataset:** <https://huggingface.co/datasets/khoadole/opsharness-dataset>. It is pinned at revision `cdcb55b2fecdc3be7c997aded01730ff638cfe53` and has three configurations: `knowledge_base`, `services` and `scenarios`. `data/README.md` is its dataset card, and the local `data/` copy stays the source of truth for offline tests. To republish after a change:

```bash
uvx --from huggingface_hub hf auth login
uvx --from huggingface_hub hf upload khoadole/opsharness-dataset data . --repo-type dataset \
  --include "*.jsonl" --include "README.md"
```

## Limitations

- There is no authentication. Approval IDs identify records but do not prove who decided, so the demo binds to localhost.
- Single process. `POST /runs` blocks until the run completes or pauses. A run interrupted by a crash is marked `INTERRUPTED` at the next startup, not resumed.
- Incidents are deduplicated per approval, not per outage.
- Search is keyword overlap over 12 runbooks. The rule-based provider is a demo heuristic: it treats the word "incident" as a request to draft one.
- Free-text answers from a live model cannot be verified. Only the structured `incident` field is server-authoritative. The live evaluation is a small sample (27 trials), not a benchmark.

## Future improvements

- Operator authentication with an audit trail.
- Background workers with leases, so runs survive restarts and `POST /runs` can return immediately.
- PostgreSQL, plus an outbox with provider-side idempotency for a real ticketing system.
- OpenTelemetry export built from the existing structured events.
- A larger held-out live evaluation set, plus coverage reporting in CI.
