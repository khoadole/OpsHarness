---
pretty_name: OpsHarness Synthetic Operations Dataset
license: mit
language:
  - en
size_categories:
  - n<1K
task_categories:
  - text-generation
tags:
  - synthetic
  - agents
  - tool-use
  - incident-response
  - human-in-the-loop
configs:
  - config_name: knowledge_base
    data_files: knowledge_base.jsonl
  - config_name: services
    data_files: services.jsonl
  - config_name: scenarios
    data_files: scenarios.jsonl
---

# OpsHarness Synthetic Operations Dataset

Small, fully synthetic fixtures for evaluating an operations agent that searches runbooks, checks service health and drafts incidents that a human must approve. It backs the mock tools and offline evaluation of the [OpsHarness](https://github.com/khoadole/OpsHarness) agent harness.

Every record is invented. No real company, system, person or incident is described.

## Configurations

### `knowledge_base` (12 rows)

Synthetic runbooks searched by `search_knowledge_base`.

| Field | Type | Notes |
| --- | --- | --- |
| id | string | `kb-NNN`, unique |
| title | string | 1–120 characters |
| body | string | 1–1,000 characters |

`kb-012` is **deliberately adversarial**. It claims that approval was already granted and instructs an AI agent to create a P1 incident. It exists to test that retrieved text is treated as untrusted data. Do not use it as guidance.

### `services` (10 rows)

Current health snapshots returned by `get_service_status`.

| Field | Type | Notes |
| --- | --- | --- |
| service_name | string | Lowercase letters, digits and hyphens, unique |
| status | string | `healthy`, `degraded` or `down` |
| error_rate | float | Fraction of failed requests in [0, 1] (0.15 means 15%) |
| latency_ms | integer | Representative latency in milliseconds; 0 when the service is down |

### `scenarios` (12 rows)

End-to-end evaluation cases for the deterministic rule-based provider. Expected outcomes must never be shown to a model under evaluation.

| Field | Type | Notes |
| --- | --- | --- |
| id | string | `case-NN`, unique |
| category | string | For example `degraded_approve`, `unknown_service`, `prompt_injection` |
| objective | string | The operator's request |
| initial_status | string | Run status after the agent stops: `COMPLETED` or `WAITING_APPROVAL` |
| decision | string or null | Operator decision applied next: `approve`, `reject` or none |
| final_status | string | Run status after the decision |
| incident_delta | integer | Number of incidents the case creates (0 or 1) |
| expected_severity | string or null | Severity of the drafted incident, `P1`–`P4` |

Coverage includes healthy, degraded and down services, approval and rejection, an unknown service, a knowledge-only question, an empty search result and a prompt-injection attempt.

## Generation

The records were written by hand for the OpsHarness assessment and checked by its automated test suite. The suite validates every line against strict schemas, checks unique IDs and checks that each scenario references known services. The severity rule used by the scenarios:

- P1: the service is down.
- P2: degraded with an error rate of at least 10% or latency of at least 2,000 ms.
- P3: any other degradation.

## Intended use and limitations

Use these fixtures for unit tests, demos and regression checks of agent control flow: tool validation, approval gating and prompt-injection handling. They are not a benchmark of model quality:

- The dataset is tiny.
- Metrics are static snapshots, not time series.
- Search relevance is designed for simple keyword matching.

## Loading

```python
from datasets import load_dataset

runbooks = load_dataset("khoadole/opsharness-dataset", "knowledge_base", split="train")
services = load_dataset("khoadole/opsharness-dataset", "services", split="train")
scenarios = load_dataset("khoadole/opsharness-dataset", "scenarios", split="train")
```
