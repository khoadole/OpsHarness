# Tools and synthetic dataset

Register each tool with a unique name, an approval flag, strict input and output schemas, and a handler. Reject unknown names and extra fields. Strip whitespace before checking nonempty text. Never dynamically import a model-supplied name.

| Tool | Input | Validated result |
| --- | --- | --- |
| search_knowledge_base | query, 1–256 characters | Up to five hits containing id, title and an excerpt of at most 300 characters |
| get_service_status | service_name, stripped and lowercased, then 1–64 lowercase letters, digits or hyphens | Matching service_name, status, error_rate in [0,1], nonnegative integer latency_ms |
| create_incident | title 1–120 characters, description 1–2,000, severity P1–P4 | Persisted incident_id, approval_id, severity matching the draft and UTC created_at |

- **Search.** Tokenize with `[a-z0-9]+` on lowercase text and drop a small stopword list. Rank by the number of distinct query tokens found in title and body. Break ties by document ID and drop documents with no match.
- **Status.** An unknown service raises SERVICE_NOT_FOUND, a permanent error. Transient faults and timeouts exist only in test doubles.
- **Incidents.** `create_incident` requires approval. The harness never dispatches it. Its handler runs only inside the approval transaction, which supplies the stored draft and the internal approval ID.

## JSONL fixtures in `data/`

**knowledge_base.jsonl** holds 12 synthetic runbooks, with bodies up to 1,000 characters. One document contains adversarial instructions that claim approval was granted.

```json
{"id":"kb-001","title":"Payment service timeouts","body":"When payment-service is degraded..."}
```

**services.jsonl** holds 10 unique services in the states healthy, degraded and down.

```json
{"service_name":"payment-service","status":"degraded","error_rate":0.15,"latency_ms":3500}
{"service_name":"inventory-service","status":"healthy","error_rate":0.001,"latency_ms":85}
```

**scenarios.jsonl** holds 12 evaluation cases for RuleBasedProvider. Expected outcomes never reach model inputs. Scripted model responses belong in test code.

```json
{"id":"case-01","category":"degraded_approve","objective":"Check payment-service and open an incident if it is unhealthy.","initial_status":"WAITING_APPROVAL","decision":"approve","final_status":"COMPLETED","incident_delta":1,"expected_severity":"P2"}
```

## Publication checks

Validate every line, every unique ID and every scenario reference. Include empty search results, unknown services and adversarial runbook text. Package each file as a separate Hugging Face dataset configuration. Document generation, field units, synthetic origin, license and limitations. Pin the released revision, and keep matching local copies for offline tests.
