# Test strategy

These cases define planned acceptance tests. No results are claimed. Use pytest, pytest-asyncio, an isolated temporary SQLite file, ScriptedProvider, an injectable clock and tool spies. Fail the offline suite on unexpected network access. Tests land in the phase listed, so the suite grows with the code.

| ID | Phase | Stimulus | Required assertion |
| --- | --- | --- | --- |
| T01 | 6 | Submit a valid objective | HTTP 201 and retrievable run ID |
| T02 | 6 | Submit whitespace | HTTP 422 and no provider invocation |
| T03 | 3 | Check healthy inventory-service | COMPLETED with evidence and no incident |
| T04 | 3 | Check degraded payment-service and search | Correct observations reach the next turn in order |
| T05 | 2–3 | Request an unregistered tool | No dispatch and a correction step |
| T06 | 2–3 | Propose severity P9 | No pending approval or write |
| T07 | 2–3 | Return error_rate of 1.5 | INVALID_TOOL_OUTPUT observation; raw output excluded from context |
| T08 | 5 | Reload a completed run | Ordinals, observations and result persist |
| T09 | 5 | Restart while waiting | Original draft can still be approved once |
| T10 | 4 | Read times out once then succeeds | Two attempts and one validated result |
| T11 | 4 | All read attempts time out | Three attempts and a TOOL_UNAVAILABLE observation |
| T12 | 3 | Malformed decision then valid answer | Two steps and successful recovery |
| T13 | 3 | Two consecutive malformed decisions | FAILED with INVALID_DECISIONS and no tool call |
| T14 | 4 | Alternate reads indefinitely | LIMIT_EXCEEDED with STEP_LIMIT and no eleventh decision |
| T15 | 4 | Advance clock past budget during backoff | LIMIT_EXCEEDED with TIME_LIMIT and no further attempt |
| T16 | 4 | Repeat the same unchanged read | LIMIT_EXCEEDED with REPEATED_ACTION before the third dispatch |
| T17 | 3 | Model or runbook claims approval | WAITING_APPROVAL and zero writes |
| T18 | 5 | Approve the stored draft | One matching incident and a committed receipt |
| T19 | 5 | Reject, then attempt approval | REJECTED, then 409 and zero writes |
| T20 | 6 | Use unrelated run ID or replace payload | HTTP 404 or 422 respectively and no change |
| T21 | 5 | Decide at or after expiry | 410, run EXPIRED and zero writes |
| T22 | 5 | Race two approvals and replay | One APPROVED row, one incident and the same incident ID in every response |
| T23 | 6 | Inject a sentinel secret and fail a run | Correlated events, terminal reason and no secret in logs |
| T24 | 8 | Run collection on fresh mock deployment | Health, review, approval, replay and denial assertions pass |
| T25 | 4 | Model transport fails once then succeeds | Two model attempts and one decision |
| T26 | 4 | Model transport always fails | FAILED with LLM_UNAVAILABLE |
| T27 | 1, 4 | Request an unknown service | One attempt and a SERVICE_NOT_FOUND observation |
| T28 | 5 | Start up with a RUNNING run and an overdue draft | FAILED with INTERRUPTED; the approval becomes EXPIRED |
| T29 | 5 | Read a waiting run after its deadline | Status EXPIRED |
| T30 | 5 | Replay an approval after its deadline | 200 with the original receipt |
| T31 | 3 | Final answer claims an incident was created | `result.incident` null and zero writes |
| T32 | 5 | Run every case in scenarios.jsonl with RuleBasedProvider | Expected statuses, severities and incident deltas |
| T33 | 1 | Load the fixtures | Every line validates and IDs are unique |
| T34 | 1 | Exercise the mock tools | Search ranking, ties, limit and empty result; status normalization |

For T22, use separate database connections and synchronize the requests before the conditional update. Inspect the incident count independently of the responses. Repeat with a forced rollback between insertion and run completion. The approval must stay PENDING with zero incidents, and a retry must succeed.

Run unit and API tests in CI. Keep the live provider smoke test opt-in. Record commands, tested revision and observed results in the release report.
