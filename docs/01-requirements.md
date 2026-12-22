# Requirements and acceptance criteria

An operator needs to investigate a service and decide whether to open an incident. The operator should be able to inspect the evidence, reject a draft and confirm whether a write actually happened.

## Reference scenarios

- **Healthy service** — Check inventory-service. Return the observed status and create no incident.
- **Degraded service** — Investigate payment-service, find the timeout runbook and propose a P2 incident. Stop until the operator decides.
- **Unavailable evidence** — If a status check exhausts its retry budget, report the missing evidence. Never describe a failed check as a healthy result.

## Acceptance matrix

| ID | Required behavior | Evidence in the [test plan](08-testing-strategy.md) |
| --- | --- | --- |
| R1 | Accept a nonempty objective over HTTP and return a run ID | T01–02 |
| R2 | Alternate model decisions and validated observations across multiple steps | T03–04 |
| R3 | Reject unknown tools, invalid arguments and invalid outputs | T05–07 |
| R4 | Persist state, ordered history and pending drafts across restart | T08–09 |
| R5 | Bound tool failures, timeouts and malformed model responses | T10–13 |
| R6 | Enforce step, elapsed time and repetition limits | T14–16 |
| R7 | Require a fresh, explicit decision for the exact incident payload | T17–22 |
| R8 | Correlate sanitized logs, steps and terminal reasons | T23 |
| R9 | Exercise the API offline from a clean checkout | T24 |

## Scope

The first release targets a local, single-operator demonstration with synthetic records. Only three registered tools may run. Incident creation is the sole side effect. Production ticketing, multi-tenant access control, autonomous remediation and a web UI are out of scope.

## Release evidence

Publish runnable code, a short design report, tested setup commands, an importable Postman collection and a public Hugging Face dataset with a dataset card. Verify all submission links while signed out. Track delivery in the [implementation plan](09-implementation-plan.md).
