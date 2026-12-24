# HTTP API specification

Base URL `http://localhost:8000`. Interactive OpenAPI docs are served at `/docs`. All bodies use JSON. IDs below are shortened for readability. Bind the demo to localhost. The approval route assumes a trusted local operator and is never exposed as an LLM tool.

| Method | Path | Success |
| --- | --- | --- |
| GET | /health | 200 `{"status":"ok","provider":"mock"}` after a database check, otherwise 503 |
| POST | /api/v1/runs | 201 RunResponse, including paused or failed runs |
| GET | /api/v1/runs/{id} | 200 RunResponse |
| GET | /api/v1/runs/{id}/steps | 200 steps ordered by ordinal |
| POST | /api/v1/runs/{id}/approvals/{approval_id} | 200 RunResponse, also for an identical replay |
| GET | /api/v1/incidents | 200 committed incidents |

## Start a run

```json
{"objective":"Check payment-service and open an incident if it is unhealthy."}
```

Require 1–2,000 characters after trimming. Reject unknown fields. Every run endpoint returns the same RunResponse shape.

```json
{
  "id": "run_01",
  "objective": "Check payment-service and open an incident if it is unhealthy.",
  "status": "WAITING_APPROVAL",
  "termination_reason": null,
  "step_count": 3,
  "approval": {
    "id": "approval_01",
    "status": "PENDING",
    "expires_at": "2026-12-22T17:00:00Z",
    "tool": "create_incident",
    "payload": {
      "title": "Payment service degradation",
      "description": "15% errors and 3500 ms latency on payment-service.",
      "severity": "P2"
    }
  },
  "result": null,
  "created_at": "2026-12-22T16:00:00Z",
  "updated_at": "2026-12-22T16:00:01Z"
}
```

## Decide

POST to `/api/v1/runs/run_01/approvals/approval_01` with exactly one field. Allowed decisions are `approve` and `reject`.

```json
{"decision":"approve"}
```

```json
{
  "id": "run_01",
  "status": "COMPLETED",
  "termination_reason": "INCIDENT_CREATED",
  "approval": {"id": "approval_01", "status": "APPROVED", "...": "..."},
  "result": {
    "answer": "Created incident inc_01 (P2).",
    "incident": {"incident_id": "inc_01", "approval_id": "approval_01", "severity": "P2", "created_at": "2026-12-22T16:05:00Z"}
  },
  "...": "..."
}
```

`result` is null while running or waiting. Otherwise it holds `answer` and `incident`, and only the server sets `incident`. A rejection returns REJECTED with a null result. Failed and limited runs carry a termination reason.

## Errors

Use an envelope such as `{"error":{"code":"APPROVAL_EXPIRED","message":"Start a new run."}}`.

| HTTP | Code | When |
| --- | --- | --- |
| 404 | RUN_NOT_FOUND, APPROVAL_NOT_FOUND | Missing ID, or approval belongs to another run |
| 409 | DECISION_CONFLICT | A different decision was already recorded |
| 410 | APPROVAL_EXPIRED | Decided at or after `expires_at` |
| 422 | VALIDATION_ERROR | Invalid body, including extra fields |
| 503 | PERSISTENCE_UNAVAILABLE | Write rolled back. The approval is still PENDING and may be retried |

## Postman collection

`postman/OpsHarness.postman_collection.json` (v2.1) implements this flow with test scripts. Set collection variable `base_url`. Check health and record the starting incident count. Start the reference run, assert WAITING_APPROVAL and save the IDs.

```javascript
const run = pm.response.json();
pm.collectionVariables.set("run_id", run.id);
pm.collectionVariables.set("approval_id", run.approval.id);
```

Inspect steps and confirm no new incident. Approve, replay the approval and verify exactly one new incident. Start a fresh run before testing rejection, confirm that a later approval returns 409, and verify the incident count stays unchanged. The collection contains no credentials. Run it in order with the Collection Runner or `npx newman run postman/OpsHarness.postman_collection.json`.
