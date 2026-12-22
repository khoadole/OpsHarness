# Tools and synthetic dataset

Register each tool with a unique name, risk class, strict input and output schemas, and handler. Reject unknown names and extra fields. Normalize whitespace before checking nonempty text. Never dynamically import a model-supplied name.

| Tool | Input | Validated result |
| --- | --- | --- |
| search_knowledge_base | query, 1–256 characters | Up to five matches containing id, title and excerpt |
| get_service_status | service_name, 1–64 lowercase letters, digits or hyphens | Matching service_name, status, error_rate in [0,1], nonnegative integer latency_ms |
| create_incident | title 1–120 characters, description 1–2,000, severity P1–P4 | Persisted incident_id, severity matching the draft and UTC created_at |

Search by descending count of distinct matching lowercase tokens in title and body. Break ties by document ID. Return an empty list for no matches. Treat unknown services as SERVICE_NOT_FOUND. Only the approval service supplies an internal approval ID to the incident handler.

## Proposed JSONL fixtures

**knowledge_base.jsonl** — target 30 synthetic runbooks. Keep excerpts within 500 characters.

```json
{"id":"kb-001","title":"Payment timeout","body":"Check payment-service latency and error rate. Review upstream availability before escalation."}
```

**services.jsonl** — target 15 unique services. Supported states are healthy, degraded and down.

```json
{"service_name":"payment-service","status":"degraded","error_rate":0.15,"latency_ms":3500}
{"service_name":"inventory-service","status":"healthy","error_rate":0.001,"latency_ms":85}
```

**scenarios.jsonl** — target 20 evaluation cases. Keep expected outcomes out of model inputs. Scripted model responses belong in test fixtures.

```json
{"id":"case-01","objective":"Check payment-service and open an incident if it is unhealthy.","initial_status":"WAITING_APPROVAL","decision":"approve","final_status":"COMPLETED","incident_delta":1}
{"id":"case-02","objective":"Check inventory-service.","initial_status":"COMPLETED","decision":null,"final_status":"COMPLETED","incident_delta":0}
```

## Publication checks

Validate every line, unique ID and scenario reference. Include empty search results, unknown services and adversarial runbook text. Keep faults such as simulated timeouts in test doubles. Package each schema as a separate Hugging Face dataset configuration. Document generation, field units, synthetic origin, license and limitations. Pin the released revision and keep matching local copies for offline tests.
