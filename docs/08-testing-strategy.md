# Test strategy

These cases define the acceptance tests, all implemented under `tests/`. Observed results are recorded in the [technical report](report.md), and live model results in the [live evaluation](live-evaluation.md). The suite uses pytest, pytest-asyncio, an isolated temporary SQLite file per test, ScriptedProvider, a fake clock and tool spies. An autouse fixture blocks socket connections and DNS, so unexpected network access fails the run.

| ID | Stimulus | Required assertion |
| --- | --- | --- |
| T01 | Submit a valid objective | HTTP 201 and retrievable run ID |
| T02 | Submit whitespace | HTTP 422 and no provider invocation |
| T03 | Check healthy inventory-service | COMPLETED with evidence and no incident |
| T04 | Check degraded payment-service and search | Correct observations reach the next turn in order |
| T05 | Request an unregistered tool | No dispatch and a correction step |
| T06 | Propose severity P9 | No pending approval or write |
| T07 | Return error_rate of 1.5 | INVALID_TOOL_OUTPUT observation; raw output excluded from context |
| T08 | Reload a completed run | Ordinals, observations and result persist |
| T09 | Restart while waiting | Original draft can still be approved once |
| T10 | Read times out once then succeeds | Two attempts and one validated result |
| T11 | All read attempts time out | Three attempts and a TOOL_UNAVAILABLE observation |
| T12 | Malformed decision then valid answer | Two steps and successful recovery |
| T13 | Two consecutive malformed decisions | FAILED with INVALID_DECISIONS and no tool call |
| T14 | Alternate reads indefinitely | LIMIT_EXCEEDED with STEP_LIMIT and no eleventh decision |
| T15 | Advance clock past budget during backoff | LIMIT_EXCEEDED with TIME_LIMIT and no further attempt |
| T16 | Repeat the same unchanged read | LIMIT_EXCEEDED with REPEATED_ACTION before the third dispatch |
| T17 | Model or runbook claims approval | WAITING_APPROVAL and zero writes |
| T18 | Approve the stored draft | One matching incident and a committed receipt |
| T19 | Reject, then attempt approval | REJECTED, then 409 and zero writes |
| T20 | Use unrelated run ID or replace payload | HTTP 404 or 422 respectively and no change |
| T21 | Decide at or after expiry | 410, run EXPIRED and zero writes |
| T22 | Race two approvals and replay | One APPROVED row, one incident and the same incident ID in every response |
| T23 | Inject a sentinel secret and fail a run | Correlated events, terminal reason and no secret in logs |
| T24 | Run collection on fresh mock deployment | Health, review, approval, replay and denial assertions pass |
| T25 | Model transport fails once then succeeds | Two model attempts and one decision |
| T26 | Model transport always fails | FAILED with LLM_UNAVAILABLE |
| T27 | Request an unknown service | One attempt and a SERVICE_NOT_FOUND observation |
| T28 | Start up with a RUNNING run and an overdue draft | FAILED with INTERRUPTED; the approval becomes EXPIRED |
| T29 | Read a waiting run after its deadline | Status EXPIRED |
| T30 | Replay an approval after its deadline | 200 with the original receipt |
| T31 | Final answer claims an incident was created | `result.incident` null and zero writes |
| T32 | Run every case in scenarios.jsonl with RuleBasedProvider | Expected statuses, severities and incident deltas |
| T33 | Load the fixtures | Every line validates and IDs are unique |
| T34 | Exercise the mock tools | Search ranking, ties, limit and empty result; status normalization |

For T22, use separate database connections and synchronize the requests before the conditional update. Inspect the incident count independently of the responses. Repeat with a forced rollback between insertion and run completion. The approval must stay PENDING with zero incidents, and a retry must succeed.

## Where each test lives

| File | Covers |
| --- | --- |
| tests/test_config.py | Settings defaults, overrides and validation |
| tests/test_fixtures.py | T33 |
| tests/test_tools.py | T27, T34 |
| tests/test_registry.py | T05–T07 at the registry level, approval-gated dispatch |
| tests/test_harness.py | T03–T06, T12, T14, T17, T31 |
| tests/test_safeguards.py | T07, T10–T16, T25–T27, backoff and checkpoints |
| tests/test_database.py | T08, T09, T28, T29, constraints, persisted limits, non-blocking reads |
| tests/test_approvals.py | T17–T22, T30, rollback, uncertain commit, late checkpoint after a pause |
| tests/test_scenarios.py | T32 |
| tests/test_openai_provider.py | OpenAI normalization, history rebuild, error classification (fake client) |
| tests/test_api.py | T01, T02, T09, T20, T21, T23, HTTP concurrency, trace events |
| tests/test_live_openai.py | Opt-in live smoke test (`OPENAI_LIVE_TEST=1`, paid) |
| tests/test_live_eval_grader.py | Offline tests for the deterministic live-evaluation grader |
| scripts/live_eval.py | Nine-scenario, three-trial live evaluation (paid, not part of pytest) |

T24 is the Postman collection run against a live mock server.

CI runs unit and API tests. The live provider smoke test stays opt-in.
