# HTTP API reference

Auth: `Authorization: Bearer rhetra_<scope>_<env>_<random>` on every request except `GET /api/v2/health`.

Base URL: `https://api.rhetra.io` (production) or `https://staging.api.rhetra.io` (staging).

## `POST /api/v2/check`

Run a Rhetra compliance check.

### Request

```json
{
  "actor_id": "agent-1",
  "action_type": "TRANSMIT",
  "resource_type": "EMAIL",
  "resource_id": "msg-789",
  "natural_language_action": "send appointment reminder",
  "jurisdiction": "US-CO",
  "domains": ["HEALTHCARE"],
  "context": {
    "data_classes": ["PHI"],
    "purpose_of_use": "TREATMENT",
    "recipient_type": "EXTERNAL_THIRD_PARTY",
    "consent_status": "OBTAINED",
    "session_id": "session-42"
  },
  "client_local_receipt_id": "lrcpt_optional_for_correlation"
}
```

| Field                       | Required | Notes                                                  |
|-----------------------------|----------|--------------------------------------------------------|
| `actor_id`                  | yes      | Stable identifier for the agent or human.              |
| `action_type`               | yes      | One of the [11 canonical verbs](action-types.md).     |
| `resource_type`             | yes      | Domain object the action targets.                      |
| `resource_id`               | no       | Specific instance identifier.                          |
| `natural_language_action`   | no       | Logged but not used for the decision.                  |
| `jurisdiction`              | yes      | String or array of strings.                            |
| `domains`                   | yes      | Array of domain tags (HEALTHCARE, FINANCIAL, ...).    |
| `context`                   | no       | Free-form context bag with hoisted fields.             |
| `client_local_receipt_id`   | no       | Echoed back for trace correlation.                     |
| `organization_id`           | no       | Override; defaults to caller's org from the API key.  |
| `workflow_id`               | no       | Pin a workflow trace.                                  |

### Response (200)

```json
{
  "outcome": "ALLOW",
  "decision_id": "dec_xxx",
  "ci_receipt_id": "rcpt_xxx",
  "decision_log_id": "dlog_xxx",
  "ci_intervention": "PROCEED",
  "tier": "HIGH",
  "routing_recommendation": "REMOTE_CHECK",
  "findings": [],
  "context_requests": [],
  "modifications": [],
  "disclosures": [],
  "explanation": "...",
  "corpus_snapshot_hash": "snap_xxx",
  "client_local_receipt_id": "lrcpt_xxx",
  "elapsed_ms": 187
}
```

### Response (409 — HARD_STOP)

```json
{
  "outcome": "NEEDS_HUMAN_REVIEW",
  "decision_id": "dec_xxx",
  "ci_receipt_id": "rcpt_xxx",
  "ci_intervention": "HARD_STOP",
  "reason": "PHI heading to non-BAA recipient",
  "findings": [...],
  "elapsed_ms": 24
}
```

### Response (422 — DATA_GAP)

```json
{
  "outcome": "DATA_GAP",
  "decision_id": "dec_xxx",
  "ci_receipt_id": "rcpt_xxx",
  "ci_intervention": "REQUEST_AGENT_CONTEXT",
  "missing_fields": ["consent_status"],
  "context_requests": [
    { "field": "consent_status", "reason": "PHI TRANSMIT requires consent" }
  ],
  "elapsed_ms": 18
}
```

### Response (503 — durable evidence failure)

```json
{
  "error": "Durable evidence write failed; no decision emitted",
  "decision_id": "dec_xxx",
  "ci_receipt_id": "rcpt_xxx"
}
```

The check ran but no decision was emitted. Retry with backoff.

## `POST /api/v2/classify`

Read-only. Returns the action's tier without running the gate or resolver.

```json
// Request
{
  "action_type": "TRANSMIT",
  "resource_type": "EMAIL",
  "context": { "data_classes": ["PHI"], "recipient_type": "EXTERNAL_THIRD_PARTY" }
}

// Response
{
  "tier": "HIGH",
  "effect": "TRANSMIT",
  "exposure": "EXTERNAL_THIRD_PARTY",
  "reversibility": "IRREVERSIBLE",
  "data_sensitivity": ["PHI"],
  "routing_recommendation": "REMOTE_CHECK"
}
```

## `POST /api/v2/receipts/batch`

The SDK's two-tier runtime emits this for LOCAL_PASS rows. Direct callers normally don't.

```json
{
  "receipts": [
    {
      "client_local_receipt_id": "lrcpt_xxx",
      "actor_id": "agent-1",
      "action_type": "READ",
      "resource_type": "PATIENT_RECORD",
      "criticality_tier": "LOW",
      "policy_bundle_version": "snap_xxx",
      "sdk_version": "0.1.0a1",
      "action_input_hash": "sha256-hex",
      "occurred_at": "2026-04-28T15:00:00.000Z"
    }
  ]
}
```

Max batch size: 500.

## `GET /api/v2/health`

Public — no auth required. The Cloudflare Worker serves this from the edge:

```json
{ "status": "ok", "layer": "edge", "timestamp": "2026-04-28T15:00:00.000Z" }
```

The droplet has a deeper variant at the same path that probes the DB, classifier, and CI receipt table:

```json
{
  "status": "ok",
  "timestamp": "2026-04-28T15:00:00.000Z",
  "uptime_seconds": 3600,
  "checks": {
    "db": { "status": "ok", "latency_ms": 4 },
    "classifier": { "status": "ok", "latency_ms": 1 },
    "ci_receipts": { "status": "ok", "latency_ms": 3 }
  }
}
```

## API key endpoints

See [authentication](../authentication.md):

- `POST /api/v2/api-keys/provision`
- `POST /api/v2/api-keys/revoke`
- `GET /api/v2/api-keys`
