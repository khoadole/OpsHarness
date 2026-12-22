# HTTP API specification

Proposed base URL `http://localhost:8000`. All bodies use JSON. IDs below are shortened for readability. Bind the demo to localhost. The approval route assumes a trusted local operator and is never exposed as an LLM tool.

| Method | Path | Success |
| --- | --- | --- |
| GET | /health | 200 readiness |
| POST | /api/v1/runs | 201 persisted run, including paused or failed runs |
| GET | /api/v1/runs/{id} | 200 current state and result |
| GET | /api/v1/runs/{id}/steps | 200 steps ordered by ordinal |
| POST | /api/v1/runs/{id}/approvals/{approval_id} | 200 decision result or identical replay |
| GET | /api/v1/incidents | 200 committed incidents |

## Start a run

```json
{"objective":"Check payment-service and open an incident if it is unhealthy."}
```

Require 1–2,000 characters after trimming. Reject unknown fields.

```json
{
  "id": "run_01",
  "status": "WAITING_APPROVAL",
  "step_count": 3,
  "approval": {
    "id": "approval_01",
    "expires_at": "2026-12-22T17:00:00Z",
    "tool": "create_incident",
    "payload": {
      "title": "Payment service degradation",
      "description": "15% errors and 3500 ms latency on payment-service.",
      "severity": "P2"
    }
  },
  "result": null
}
```

## Decide

POST to `/api/v1/runs/run_01/approvals/approval_01` with exactly one field. Allowed decisions are `approve` and `reject`.

```json
{"decision":"approve"}
```

```json
{"id":"run_01","status":"COMPLETED","result":{"incident_id":"inc_01","severity":"P2"}}
```

A rejection returns REJECTED and a null result. A terminal run without a write may return a text answer. A failed or limited run exposes a termination reason.

## Errors

Use an envelope such as `{"error":{"code":"APPROVAL_EXPIRED","message":"Start a new run."}}`. Return 404 for missing or unrelated IDs, 409 for conflicting decisions, 410 for expiry, 422 for invalid input and 503 when persistence is unavailable.

## Postman collection plan

Set collection variable `base_url`. Check health and record the starting incident count. Start the reference run, assert WAITING_APPROVAL and save the IDs.

```javascript
const run = pm.response.json();
pm.collectionVariables.set("run_id", run.id);
pm.collectionVariables.set("approval_id", run.approval.id);
```

Inspect steps and confirm no new incident. Approve manually, replay approval and verify exactly one new incident. Start a fresh run before testing rejection. Verify the incident count stays unchanged. Export the collection without credentials.
