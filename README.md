# OpsHarness

A proposed FastAPI service for investigating operational issues with an LLM. The model can request a documentation search, check a service, or draft an incident. Only the harness can execute tools, and an operator must approve each incident before it is created.

**Status — Design only.** This repository contains the specifications and implementation plan. The application, tests, Postman collection and public dataset are pending.

## Example workflow

> Check payment-service and open an incident if it is unhealthy.

1. The harness records the objective and checks the service through a mock tool.
2. The service reports 15% errors and 3,500 ms latency. The agent retrieves a matching runbook.
3. The API returns a pending P2 incident with its title, description and approval ID. No incident exists yet.
4. Approval creates one incident from the stored draft. Rejection ends the run without a write. The execution history explains either outcome.

## Design documents

| Document | What it covers |
| --- | --- |
| [Requirements](docs/01-requirements.md) | Scope and acceptance criteria |
| [Architecture](docs/02-system-architecture.md) | Components, trust boundaries and design choices |
| [Agent harness](docs/03-agent-harness.md) | Execution loop, state transitions and resumption |
| [Database](docs/04-database-design.md) | Schema, transactions and deduplication |
| [API](docs/05-api-specification.md) | Requests, responses and Postman workflow |
| [Tools and dataset](docs/06-tools-and-dataset.md) | Contracts and synthetic fixtures |
| [Safety and reliability](docs/07-safety-and-reliability.md) | Approval, budgets, retries and traces |
| [Test strategy](docs/08-testing-strategy.md) | Scenarios and expected outcomes |
| [Implementation plan](docs/09-implementation-plan.md) | Build order and release checks |

## Planned reviewer experience

Mock mode will use local fixtures and a deterministic RuleBasedProvider so reviewers can exercise the approval flow without credentials. Automated tests use a separate ScriptedProvider. A separate OpenAI adapter will support live model calls. Both paths will share the same validation, policy and persistence code.

Run instructions and links to verified artifacts will be added with the implementation.
