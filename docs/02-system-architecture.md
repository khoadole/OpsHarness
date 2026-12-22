# System architecture

The application owns tool dispatch, persistence and approval. The model proposes one action per turn. The same harness handles scripted decisions and live model responses.

```mermaid
flowchart TD
    U[Operator or Postman] --> API[FastAPI routes]
    API --> H[Agent harness]
    H <--> M[Mock or OpenAI adapter]
    H --> V[Schema validation and policy]
    V -->|Read| R[Search and status tools]
    R --> F[Local JSONL fixtures]
    R --> O[Validate observations]
    O --> H
    V -->|Write proposal| A[Pending approval]
    A --> DB[(SQLite)]
    API -->|Decision| D[Approval service]
    D -->|Approved draft only| I[Incident tool]
    I --> DB
    H <--> DB
    H --> L[Structured trace events]
```

## Responsibilities

| Module | Owns | Boundary |
| --- | --- | --- |
| api | HTTP schemas, status codes, request IDs | Delegates business rules |
| agent | Loop, budgets, policy, transitions | No provider-specific messages |
| llm | Provider credentials and response normalization | Returns a final answer or one tool request |
| tools | Registry, typed inputs and outputs, fixture access | Cannot grant approval |
| database | SQLAlchemy sessions, atomic updates, history | No transaction held during model calls |
| core | Settings, clock, redaction and logging | No secrets in traces |

## Design choices

- Python 3.12, FastAPI and Pydantic provide typed HTTP and tool contracts. A small custom loop exposes the exact points where limits and policy apply.
- SQLite keeps setup local and makes an atomic mock incident write possible. A single worker simplifies recovery. Concurrent decisions still require database constraints.
- A request runs until a terminal state or approval pause. The API returns the draft immediately at that boundary. A decision is a new request, so human review occupies no open connection.
- Local keyword search keeps results reproducible. Semantic retrieval would require separate relevance tests.

## Failure boundaries and evolution

A restart preserves pending decisions. Interrupted active runs are marked failed during single-worker startup. Automatic replay of arbitrary in-flight operations is outside the first release.

For shared deployment, add authenticated operator identities and authorization, move to PostgreSQL, and introduce durable workers with leases. For remote ticketing, use an outbox and provider-side idempotency with reconciliation. Export correlated traces before scaling beyond one process.
