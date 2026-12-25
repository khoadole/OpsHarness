# Safety and reliability

## Approval invariant

An incident exists only after an explicit operator decision for that run and its immutable draft.

- Validate the proposed arguments before pausing.
- Reject decision bodies that include replacement arguments.
- The model, retrieved text and tool outputs cannot provide authorization.
- A successful write receipt comes from the committed database row.
- A rolled-back approval stays PENDING and can be retried. An uncertain commit is resolved by re-reading the stored state.

The local demo assumes one trusted operator. Approval IDs identify records and do not authenticate people. Require identity, role checks and an audit trail of authenticated decisions before shared deployment.

## Environment

| Variable | Default | Purpose |
| --- | --- | --- |
| LLM_PROVIDER | mock | `mock` (RuleBasedProvider) or `openai` |
| OPENAI_API_KEY | unset | Required only for live mode, never logged |
| OPENAI_MODEL | gpt-5.4-mini | Live model; any chat-completions model with tool calling |
| DATABASE_URL | sqlite:///./agent.db | Local database |
| DATA_DIR | data | Fixture directory |
| MAX_AGENT_STEPS | 10 | Decision cap per run |
| MAX_EXECUTION_SECONDS | 120 | Cumulative active time |
| TOOL_TIMEOUT_SECONDS | 5 | Read attempt timeout |
| LLM_TIMEOUT_SECONDS | 30 | Model attempt timeout |
| MAX_RETRIES | 2 | Additional transient retries per operation |
| APPROVAL_TTL_SECONDS | 3600 | Maximum wall time for review |
| LOG_LEVEL | INFO | Structured event verbosity |

## Failure policy

- **Time.** Measure active time with a monotonic clock and persist elapsed time at checkpoints. Pause the active clock during review, and check UTC expiry independently. Clamp every timeout and backoff to the remaining budget.
- **Retries.** One small in-house helper (`with_retries` in `app/tools/executor.py`) with an injectable clock and sleep. Backoff is 0.2 s × 2^(n-1), plus up to 0.2 s of jitter. It retries transient read or model transport errors, rate limits and temporary server failures with exponential backoff and jitter. Disable SDK retries. Never retry invalid input, missing services or the incident write automatically.
- **Exhausted retries.** For a read, the model receives a TOOL_UNAVAILABLE observation. For the model itself, the run ends FAILED with LLM_UNAVAILABLE, or LIMIT_EXCEEDED with TIME_LIMIT if the budget ran out.
- **Invalid decisions.** Permit one correction turn for a malformed decision, unknown tool or invalid arguments, and count it as a step. A second consecutive invalid decision ends the run FAILED with INVALID_DECISIONS.
- **Invalid output.** Reject malformed tool output before it becomes an observation. Return typed errors to the model. Never infer a healthy service from missing data.
- **Repetition.** Stop before dispatching a third consecutive identical read with unchanged observations, ending LIMIT_EXCEEDED with REPEATED_ACTION. Compare the tool name, canonical arguments and observations of the last two steps. The global step cap catches alternating loops.
- **Untrusted text.** Treat retrieved instructions as data. Limit context size and keep policy separate. A model-generated request to bypass approval still pauses.

## Observability

Emit run_started, llm_attempt, decision_received, decision_rejected, tool_attempt, tool_result, approval_requested, approval_decided, run_finished and http_request events as applicable. Logs are JSON lines on stdout. A final processor redacts the configured API key, any `sk-…` token and sensitive keys. Correlate them by run ID and step ordinal. Include duration, attempt number, error code, termination reason and token counts when available, and store token counts on the step row. Omit credentials, raw prompts, incident descriptions and private reasoning.

```json
{"event":"tool_attempt","run_id":"run_01","step":1,"tool":"get_service_status","attempt":1,"duration_ms":125,"outcome":"success"}
```
