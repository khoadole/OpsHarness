# Safety and reliability

## Approval invariant

An incident exists only after an explicit operator decision for that run and immutable draft. Validate the proposed arguments before pausing. Reject decision bodies that include replacement arguments. The model, retrieved text and tool outputs cannot provide authorization. A successful write receipt must come from the database.

The local demo assumes one trusted operator. Approval IDs identify records and do not authenticate people. Require identity, role checks and an audit trail of authenticated decisions before shared deployment.

## Proposed environment

| Variable | Default | Purpose |
| --- | --- | --- |
| LLM_PROVIDER | mock | mock or openai |
| OPENAI_API_KEY | unset | Required only for live mode, never logged |
| OPENAI_MODEL | gpt-4o-mini | Configurable live model |
| DATABASE_URL | sqlite:///./agent.db | Local database |
| MAX_AGENT_STEPS | 10 | Decision cap per run |
| MAX_EXECUTION_SECONDS | 120 | Cumulative active time |
| TOOL_TIMEOUT_SECONDS | 5 | Read attempt timeout |
| LLM_TIMEOUT_SECONDS | 30 | Model attempt timeout |
| MAX_RETRIES | 2 | Additional transient retries per operation |
| APPROVAL_TTL_SECONDS | 3600 | Maximum wall time for review |
| LOG_LEVEL | INFO | Structured event verbosity |

## Failure policy

- Measure active time with a monotonic clock. Persist elapsed time at checkpoints. Pause the active clock during review and check UTC expiry independently. Clamp every timeout and backoff to the remaining budget.
- Retry transient read or model transport errors, rate limits and temporary server failures with exponential backoff and jitter. Disable nested SDK retries. Never retry invalid input, missing services or the incident write automatically.
- Permit one correction turn for malformed decisions, unknown tools or invalid arguments. A second consecutive invalid decision fails the run. Each correction consumes a step.
- Reject malformed outputs before adding observations. Return typed errors to the model. Never infer a healthy service from missing data.
- Stop before dispatching a third consecutive identical read with unchanged observations. Compare normalized name, arguments and result excluding timestamps. A global step cap catches alternating loops.
- Treat retrieved instructions as untrusted text. Limit context size and keep policy separate. A model-generated request to bypass approval still pauses.

## Observability

Emit run_started, decision_received, tool_attempt, approval_requested, approval_decided and run_finished events as applicable. Correlate by run ID and step. Include duration, attempt number, error code, termination reason and token counts when available. Omit credentials, raw prompts, incident descriptions and private reasoning.

```json
{"event":"tool_attempt","run_id":"run_01","step":1,"tool":"get_service_status","attempt":1,"duration_ms":125,"outcome":"success"}
```
