# Database design

Use SQLite with foreign keys enabled on every connection. Store timestamps in UTC and IDs as server-generated UUID strings. Validate JSON fields against application schemas before writing them.

```mermaid
erDiagram
    AGENT_RUNS ||--o{ EXECUTION_STEPS : records
    EXECUTION_STEPS ||--o| APPROVALS : requests
    APPROVALS ||--o| INCIDENTS : authorizes
```

| Table | Fields | Constraints and indexes |
| --- | --- | --- |
| agent_runs | id, objective, status, step_count, active_ms, last_fingerprint, repeat_count, result_json, termination_reason, created_at, updated_at | PK id, index (status, updated_at), nonnegative counters |
| execution_steps | id, run_id, ordinal, decision_json, tool_name, args_json, observation_json, error_code, attempts, duration_ms, created_at | PK id, FK run_id, unique (run_id, ordinal) |
| approvals | id, step_id, payload_json, payload_hash, status, expires_at, decided_at, decision_actor | PK id, unique FK step_id, index (status, expires_at) |
| incidents | id, approval_id, title, description, severity, created_at | PK id, unique FK approval_id, severity in P1–P4 |

A draft belongs to a run through its step. Resolve both IDs in the approval route with a join to prevent cross-run decisions. Store the validated payload as canonical JSON and its SHA-256 digest for consistency checks. The digest grants no permission.

## Write boundaries

1. Reserve the next ordinal and increment the step counter in one transaction. Finalize the step with its observation and updated timing after the external call.
2. Commit a valid write proposal, pending approval and WAITING_APPROVAL state together. Return the draft only after commit.
3. Start a short write transaction for a decision. Verify ownership, payload integrity, remaining active budget and expiry. Update only a PENDING approval for a waiting run. Require exactly one affected row.
4. For approval, insert the incident using approval_id as the idempotency key, validate its receipt and complete the run in the same transaction. For denial, record REJECTED without inserting an incident.
5. Roll back on failure. Re-read before recording failure in a separate guarded transaction. A lost HTTP response after commit must leave the original receipt retrievable.

An identical repeated decision returns the existing result. A conflicting decision returns HTTP 409. On restart, preserve pending approvals and expire overdue drafts before accepting decisions.
