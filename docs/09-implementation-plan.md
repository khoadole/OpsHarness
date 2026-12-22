# Implementation plan

Build the offline investigation path first. Add the live model adapter only after the policy tests pass. Estimates cover a small local prototype and assume an available provider account.

| Phase | Depends on | Main files | Exit criteria | Estimate |
| --- | --- | --- | --- | --- |
| A. Bootstrap | Design | pyproject.toml, app/core, app/main.py | Clean install, typed settings and health route | 15 min |
| B. Persistence | A | app/database, app/agent/state.py | Durable steps, constraints and restart tests | 25 min |
| C. Tools | A, B | app/tools, datasets | Three typed tools and validated fixtures | 25 min |
| D. Loop | B, C | app/llm/mock.py, app/agent/harness.py | Scripted investigation obeys all budgets | 35 min |
| E. Approval | D | app/agent/policy.py, app/api | Pause, approve, reject and replay through HTTP | 35 min |
| F. Integration | E | app/llm/openai_provider.py, app/core/logging.py | Live adapter, sanitized traces and failure tests | 25 min |
| G. Verification | F | tests, Dockerfile, compose.yaml, .github/workflows | Offline suite and container smoke test | 45 min |
| H. Delivery | G | README.md, postman, docs/report.md | Artifacts verified from a clean checkout | 30 min |

## Build checkpoints

- [ ] A–C. Validate fixtures and strict schemas before implementing orchestration.
- [ ] D. Demonstrate a healthy answer, a degraded draft and bounded failure with no API key.
- [ ] E. Prove zero writes before approval, including an attempted bypass. Verify concurrent approval behavior.
- [ ] F. Run the same contracts against both providers. Document any live test skipped because credentials are unavailable.
- [ ] G. Execute the [test matrix](08-testing-strategy.md), lint, type check and inspect representative traces.
- [ ] H. Publish only after confirming the commands below and replacing plans with observed results.

## Candidate commands to verify during implementation

```bash
uv sync --locked
uv run pytest -q
uv run ruff check .
uv run mypy app
docker compose up --build
```

## Release checklist

- [ ] Include a sample environment file with safe mock defaults and no credentials.
- [ ] Export and reimport the Postman collection, then verify both decision paths.
- [ ] Publish the synthetic dataset with a dataset card and pinned revision.
- [ ] Summarize design choices, measured results, limitations and future improvements in a short report.
- [ ] Check GitHub and Hugging Face links while signed out. Submit links and responses through the assessment form.
