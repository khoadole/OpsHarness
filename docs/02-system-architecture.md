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

## Modules

| File | Owns | Boundary |
| --- | --- | --- |
| app/config.py | Typed settings from the environment | Secrets held as `SecretStr` |
| app/schemas.py | Pydantic contracts for tools, decisions and the API | Strict models reject unknown fields |
| app/tools/implementations.py | Fixture loading, mock read tools, the incident write | The write runs only inside the approval transaction |
| app/tools/registry.py | Allowlist of three tools with input and output models | Dispatches registered names only |
| app/tools/executor.py | Budget, timeouts, bounded retries, output validation | Never retries permanent errors or writes |
| app/llm/provider.py | Provider contract, decision parsing, OpenAI provider | Credentials stay inside the adapter |
| app/llm/mock.py | ScriptedProvider for tests, RuleBasedProvider for demos | Returns one raw decision |
| app/agent/state.py | AgentState, ExecutionStep, statuses, termination reasons | Plain dataclasses |
| app/agent/harness.py | The loop and its transitions | No provider-specific messages |
| app/agent/policy.py | Loop guards and the approval transaction | The only caller of the incident write |
| app/agent/prompts.py | System prompt and untrusted-observation formatting | Caps observation size |
| app/database.py | SQLAlchemy models, SQLite setup, checkpoints, recovery | No transaction open across model or tool calls |
| app/api/runs.py, app/api/approvals.py | HTTP routes and response mapping | Delegate business rules |
| app/main.py | App factory, startup recovery, logging, error envelopes | Single worker |

## Design choices

- Python 3.12, FastAPI and Pydantic provide typed HTTP and tool contracts. A small custom loop exposes the exact points where limits and policy apply.
- The harness and tool handlers are async, so timeouts use `asyncio.wait_for`. Persistence uses synchronous SQLAlchemy sessions with short transactions. The harness checkpoints through `asyncio.to_thread`. Database-only routes are plain `def` routes, which FastAPI runs in its thread pool.
- SQLite runs in WAL mode with a busy timeout. Decision transactions start with `BEGIN IMMEDIATE`, so concurrent decisions queue for the write lock instead of failing on a lock upgrade. Constraints, not process locks, guarantee one incident per approval.
- One uvicorn worker without reload (`uvicorn app.main:create_app --factory`). The container publishes the port on `127.0.0.1` only, because the approval route has no authentication.
- A request runs until a terminal state or an approval pause. The API returns the draft immediately at that boundary. A decision is a new request, so human review occupies no open connection.
- ScriptedProvider replays fixed decisions for tests. RuleBasedProvider derives decisions from the objective and prior observations for offline demos and Postman. OpenAIProvider serves live mode. All three return the same normalized decision.
- Local keyword search keeps results reproducible. Semantic retrieval would require separate relevance tests.

## Failure boundaries and evolution

A restart preserves pending decisions. If the process dies mid-run, the run stays RUNNING until the next startup marks it FAILED with reason INTERRUPTED. Automatic replay of in-flight operations is outside the first release.

For shared deployment, add authenticated operator identities and authorization, move to PostgreSQL, and introduce durable workers with leases. For remote ticketing, use an outbox and provider-side idempotency with reconciliation. Export correlated traces before scaling beyond one process.
