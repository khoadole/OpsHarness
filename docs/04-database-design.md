# Database design

Use SQLite with foreign keys, WAL journal mode and a 5 s busy timeout on every connection (`app/database.py`). Write transactions start with `BEGIN IMMEDIATE`, so writers queue for the lock instead of failing on a lock upgrade. Pure reads use a plain `BEGIN` and run concurrently with a writer under WAL. Store timestamps as UTC and return them timezone-aware. IDs are server-generated prefixed UUIDs such as `run_…`, `step_…`, `apr_…` and `inc_…`. JSON columns hold model-validated data only. `call_id` keeps the provider's tool-call ID, so the OpenAI conversation can be rebuilt from stored steps.

```mermaid
erDiagram
    AGENT_RUNS ||--o{ EXECUTION_STEPS : records
    AGENT_RUNS ||--o| APPROVALS : pauses_for
    EXECUTION_STEPS ||--o| APPROVALS : proposes
    APPROVALS ||--o| INCIDENTS : authorizes
```

| Table | Fields | Constraints |
| --- | --- | --- |
| agent_runs | id, objective, status, step_count, active_ms, result_json, termination_reason, created_at, updated_at | PK id, status in run states, nonnegative counters |
| execution_steps | id, run_id, ordinal, decision_json, tool_name, args_json, call_id, observation_json, error_code, llm_attempts, tool_attempts, duration_ms, input_tokens, output_tokens, created_at | PK id, FK run_id, unique (run_id, ordinal) |
| approvals | id, run_id, step_id, payload_json, status, created_at, expires_at, decided_at | PK id, FK run_id, unique FK step_id, status in PENDING, APPROVED, REJECTED, EXPIRED |
| incidents | id, approval_id, title, description, severity, created_at | PK id, unique FK approval_id, severity in P1–P4 |

The approval row stores the validated draft as canonical JSON. After insert, only `status` and `decided_at` change. Decision bodies cannot carry arguments, so the committed incident always equals the stored draft. Approval IDs locate records and do not authenticate anyone.

## Write boundaries

1. **Reserve a step.** Insert the step with the next ordinal and increment `step_count` in one transaction. Finalize the step after the external call. No transaction stays open during model or tool calls. A checkpoint writes only a run that is still RUNNING in the database. Once a run is paused or terminal, the stored row wins. If a checkpoint commits and then reports an error, the crash path therefore cannot turn a stored WAITING_APPROVAL run into FAILED, and `POST /runs` responds with the committed state.
2. **Pause.** Commit the draft step, the PENDING approval and WAITING_APPROVAL together. Return the draft only after commit.
3. **Decide** (`app/agent/policy.py:decide_approval`). Use one `BEGIN IMMEDIATE` transaction and check in this order:
   1. Load the approval by `id` and `run_id`. Return 404 if absent.
   2. Already APPROVED or REJECTED: return the current run for the same decision, or 409 for a different one. Already EXPIRED: return 410.
   3. If now ≥ `expires_at`, mark the approval and run EXPIRED, commit and return 410.
   4. Reject: mark the approval REJECTED and the run REJECTED.
   5. Approve: `UPDATE approvals SET status='APPROVED' WHERE id=? AND status='PENDING'`, requiring one affected row. Insert the incident keyed by `approval_id`, validate the receipt and complete the run with the result.
4. **Confirmed rollback.** An error before commit changes nothing. The approval stays PENDING, the API returns 503, and a later approve retries safely.
5. **Uncertain outcome.** If commit itself raises, re-read the approval in a new session before answering. If it is APPROVED with an incident, return the receipt. If it is still PENDING, return 503 and allow a retry. The unique `approval_id` rules out a second incident either way.

## Recovery and expiry

On startup, mark RUNNING runs FAILED with reason INTERRUPTED, then expire overdue PENDING approvals. Reads and decisions also apply expiry lazily, so a run never shows WAITING_APPROVAL after its deadline.
