# Implementation plan

Build the offline investigation path first. Add the live model adapter only after the policy tests pass. Each phase ships with its tests from the [test matrix](08-testing-strategy.md). `create_incident` stays unreachable from the loop until the approval mechanism exists.

| Phase | Depends on | Main files | Exit criteria | Estimate |
| --- | --- | --- | --- | --- |
| 0. Design fixes | Design | docs | Approved decisions reflected in the specifications | 30 min |
| 1. Bootstrap and mock tools | 0 | pyproject.toml, app/config.py, app/tools.py, data | Clean install, validated fixtures, read tools pass T27 and T33–34 | 45 min |
| 2. Registry and validation | 1 | app/registry.py | Unknown names, invalid arguments and invalid outputs rejected | 40 min |
| 3. Loop and providers | 2 | app/providers.py, app/harness.py | Scripted and rule-based runs reach a final answer or pause in memory | 75 min |
| 4. Limits and retries | 3 | app/retry.py, app/harness.py | Step, time, repetition, timeout and retry tests pass | 60 min |
| 5. Persistence and approval | 4 | app/db.py, app/repository.py, app/approvals.py | Durable runs, approval decisions, race and restart tests | 90 min |
| 6. API and OpenAI | 5 | app/api.py, app/main.py, app/openai_provider.py, app/observability.py | HTTP contract, sanitized traces, opt-in live smoke test | 60 min |
| 7. Quality and containers | 6 | Dockerfile, compose.yaml, .github/workflows | Lint, type check, offline suite and container smoke test | 40 min |
| 8. Delivery | 7 | README.md, postman, docs/report.md, dataset card | Artifacts verified from a clean checkout | 60 min |

## Build checkpoints

- [x] 0. Resolve design inconsistencies.
- [ ] 1–2. Validate fixtures and strict schemas before implementing orchestration.
- [ ] 3–4. Demonstrate a healthy answer, a degraded draft and bounded failure with no API key.
- [ ] 5. Prove zero writes before approval, including an attempted bypass. Verify concurrent approval behavior.
- [ ] 6. Run the same contracts against both providers. Document any live test skipped because credentials are unavailable.
- [ ] 7. Execute the test matrix, lint, type check and inspect representative traces.
- [ ] 8. Publish only after confirming the commands below and replacing plans with observed results.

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
