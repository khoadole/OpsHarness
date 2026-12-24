# System architecture

The application owns tool dispatch, persistence and approval. The model proposes one action per turn. The same harness handles scripted, rule-based and live model decisions.

```mermaid
flowchart TD
    U[Operator or Postman] --> API[FastAPI routes]
    API --> H[Agent harness]
    H <--> M[Scripted, rule-based or OpenAI provider]
    H --> V[Registry: schema validation and policy]
    V -->|Read| R[Search and status tools]
    R --> F[Local JSONL fixtures]
    R --> O[Validate observations]
    O --> H
    V -->|Write proposal| A[Pending approval]
    A --> DB[(SQLite)]
    API -->|Decision| D[Approval service]
    D -->|Approved draft only| I[Incident handler]
    I --> DB
    H <--> DB
    H --> L[Structured trace events]
```

## Planned modules

| File | Owns | Boundary |
| --- | --- | --- |
| app/config.py | Typed settings from the environment | Secrets never logged or returned |
| app/tools.py | Tool schemas, fixture loading, mock handlers | Cannot grant approval |
| app/registry.py | Tool registry, argument and result validation | Dispatches registered names only |
| app/providers.py | Decision contract, ScriptedProvider, RuleBasedProvider | Returns one normalized decision |
| app/openai_provider.py | OpenAI request and response mapping | Credentials stay inside the adapter |
| app/harness.py | Loop, budgets, policy, transitions | No provider-specific messages |
| app/retry.py | Bounded retries, timeouts, budget clock | Never retries permanent errors or writes |
| app/db.py | SQLAlchemy models, engine, sessions | No transaction open across model or tool calls |
| app/repository.py | Run, step and approval persistence | Guarded state transitions |
| app/approvals.py | Decisions and the incident commit | The only caller of the incident handler |
| app/api.py | HTTP schemas, status codes, RunResponse | Delegates business rules |
| app/observability.py | Structured logging and redaction | Omits credentials and incident text |
| app/main.py | App factory and startup recovery | Single worker |

## Design choices

- Python 3.12, FastAPI and Pydantic provide typed HTTP and tool contracts. A small custom loop exposes the exact points where limits and policy apply.
- The harness and tool handlers are async, so timeouts use `asyncio.wait_for`. Persistence uses synchronous SQLAlchemy sessions with short transactions. Async code calls them through `asyncio.to_thread`. Purely synchronous routes run in FastAPI's thread pool.
- SQLite runs in WAL mode with a busy timeout. Decision transactions start with `BEGIN IMMEDIATE`, so concurrent decisions queue for the write lock instead of failing on a lock upgrade. Constraints, not process locks, guarantee one incident per approval.
- One uvicorn worker without reload. The container publishes the port on `127.0.0.1` only, because the approval route has no authentication.
- A request runs until a terminal state or an approval pause. The API returns the draft immediately at that boundary. A decision is a new request, so human review occupies no open connection.
- ScriptedProvider replays fixed decisions for tests. RuleBasedProvider derives decisions from the objective and prior observations for offline demos and Postman. OpenAIProvider serves live mode. All three return the same normalized decision.
- Local keyword search keeps results reproducible. Semantic retrieval would require separate relevance tests.

## Failure boundaries and evolution

A restart preserves pending decisions. If the process dies mid-run, the run stays RUNNING until the next startup marks it FAILED with reason INTERRUPTED. Automatic replay of in-flight operations is outside the first release.

For shared deployment, add authenticated operator identities and authorization, move to PostgreSQL, and introduce durable workers with leases. For remote ticketing, use an outbox and provider-side idempotency with reconciliation. Export correlated traces before scaling beyond one process.
