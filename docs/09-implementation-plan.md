# Implementation plan

Build the offline investigation path first. Add the live model adapter only after the policy tests pass. Each phase ships with its tests from the [test matrix](08-testing-strategy.md). `create_incident` stays unreachable from the loop until the approval mechanism exists.

| Phase | Commit message | Main files | Status |
| --- | --- | --- | --- |
| 0. Design fixes | docs: resolve design inconsistencies before implementation | docs | Done |
| 1. Bootstrap | chore: initialize project and development environment | pyproject.toml, uv.lock, app/config.py | Done |
| 2. Mock tools and dataset | feat: implement mock operational tools and synthetic datasets | app/schemas.py, app/tools/implementations.py, data | Done |
| 3. Registry and executor | feat: implement tool registry and validated execution | app/tools/registry.py, app/tools/executor.py | Done |
| 4. Harness and state | feat: implement agent harness and state management | app/agent, app/llm/mock.py | Done |
| 5. Safeguards | feat: add execution safeguards and error recovery | app/tools/executor.py, app/agent/policy.py | Done |
| 6. Persistence | feat: persist agent runs and execution history | app/database.py | Done |
| 7. Human approval | feat: implement incident approval and idempotent creation | app/agent/policy.py | Done |
| 8. OpenAI | feat: integrate OpenAI tool calling provider | app/llm/provider.py | Done; live-verified with gpt-5.4-mini |
| 9. API and observability | feat: expose agent execution through REST API | app/api, app/main.py | Done |
| 10. QA | test: verify agent workflows and failure scenarios | tests | Done |
| 11. Containers and CI | build: add containerization and continuous integration | Dockerfile, compose.yaml, .github | Done; CI not yet run on GitHub |
| 12. Delivery | docs: finalize documentation and submission artifacts | README.md, docs, postman, data/README.md | Done |

## Remaining submission steps

- [x] Run the opt-in live OpenAI smoke test and the five-scenario evaluation (see the [report](report.md#live-openai-evaluation)).
- [ ] Push to GitHub and confirm the CI workflow passes.
- [ ] Publish the dataset to Hugging Face (see [tools and dataset](06-tools-and-dataset.md)) and pin its revision.
- [ ] Check GitHub and Hugging Face links while signed out. Submit links and responses through the assessment form.

## Verified commands

```bash
uv sync --locked
uv run pytest -q
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app tests
docker compose up --build
```
