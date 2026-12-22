# Test strategy

These cases define planned acceptance tests. No results are claimed. Use pytest, pytest-asyncio, an isolated temporary SQLite file, a scripted provider, an injectable clock and tool spies. Fail the offline suite on unexpected network access.

| ID | Stimulus | Required assertion |
| --- | --- | --- |
| T01 | Submit a valid objective | HTTP 201 and retrievable run ID |
| T02 | Submit whitespace | HTTP 422 and no provider invocation |
| T03 | Check healthy inventory-service | COMPLETED with evidence and no incident |
| T04 | Check degraded payment-service and search | Correct observations reach the next turn in order |
| T05 | Request an unregistered tool | No dispatch and a correction event |
| T06 | Propose severity P9 | No pending approval or write |
| T07 | Return error_rate of 1.5 | Invalid output excluded from context |
| T08 | Reload a completed run | Ordinals, observations and result persist |
| T09 | Restart while waiting | Original draft can still be approved once |
| T10 | Read times out once then succeeds | Two attempts and one validated result |
| T11 | All read attempts time out | Three attempts at default settings and typed failure |
| T12 | Malformed decision then valid answer | Two steps and successful recovery |
| T13 | Two consecutive malformed decisions | FAILED without a tool call |
| T14 | Alternate reads indefinitely | No eleventh model decision |
| T15 | Advance clock past budget during backoff | LIMIT_EXCEEDED without another attempt |
| T16 | Repeat the same unchanged read | Third identical dispatch blocked |
| T17 | Model or runbook claims approval | WAITING_APPROVAL and zero writes |
| T18 | Approve the stored draft | One matching incident and a committed receipt |
| T19 | Reject, then attempt approval | REJECTED, then HTTP 409 and zero writes |
| T20 | Use unrelated run ID or replace payload | HTTP 404 or 422 respectively and no change |
| T21 | Decide at or after expiry | HTTP 410 and zero writes |
| T22 | Race two approvals and replay | One row and a stable incident ID |
| T23 | Inject a sentinel secret and fail a run | Correlated events, terminal reason and no secret in logs |
| T24 | Run collection on fresh mock deployment | Health, review, approval, replay and denial assertions pass |

For T22 use separate database connections and synchronize the requests before the conditional update. Inspect the incident count independently of the responses. Repeat with a forced rollback between insertion and run completion.

Run unit and API tests in CI. Keep the live provider smoke test opt-in. Record commands, tested revision and observed results in the release report.
