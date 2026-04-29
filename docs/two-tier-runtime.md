# Two-tier runtime

> Most agent actions are LOW-criticality reads against internal data. The Rhetra SDK runs in-process alongside your agent runtime; classifies the action, runs Layer 1 (regex) + Layer 5 (input shape) locally, checks an exact-input cache, and only routes to the hosted gateway for material/HIGH/CRITICAL actions or on cache miss. Most actions resolve in <5ms with no network call.

## The architecture

```
┌──────────────────────────────────────────────────────────────────┐
│  Your agent runtime                                              │
│                                                                  │
│  ┌──────────┐    ┌──────────┐    ┌──────────┐                    │
│  │  Model   │ →  │ Reasoning│ →  │  Action  │                    │
│  └──────────┘    └──────────┘    └────┬─────┘                    │
│                                       │                          │
│                              ┌────────▼────────────────────┐     │
│                              │  rhetra.Client.check()      │     │
│                              │                             │     │
│                              │  1. Action Risk Classifier  │     │
│                              │  2. Local CI Layer 1 (regex)│     │
│                              │  3. Local CI Layer 5 (shape)│     │
│                              │  4. Local exact cache       │     │
│                              │                             │     │
│                              │  Decision:                  │     │
│                              │     LOCAL_PASS  (<5ms)      │     │
│                              │     LOCAL_HARD_STOP         │     │
│                              │     REMOTE_CHECK (~250ms)   │     │
│                              └────────┬────────────────────┘     │
└───────────────────────────────────────┼──────────────────────────┘
                                        │ HTTPS (only on REMOTE_CHECK)
                                        ▼
                        ┌────────────────────────────────┐
                        │  api.rhetra.io                 │
                        │  Full CI + Resolver +          │
                        │  Synchronous durable receipts  │
                        └────────────────────────────────┘
```

## How the SDK decides

The runtime classifies every check against the four-tier matrix from Phase 14 doc §2.3:

| Tier      | Examples                                                   | Routing                     |
|-----------|------------------------------------------------------------|-----------------------------|
| LOW       | READ internal data, search docs, draft text                | `LOCAL_PASS`                |
| MEDIUM    | Internal write, code edit, intra-org transmit              | Shape-cache hit → `LOCAL_PASS`; else `REMOTE_CHECK` |
| HIGH      | External transmit, export, customer-facing send            | `REMOTE_CHECK`              |
| CRITICAL  | DELETE, DEPLOY, PAY, FILE, APPROVE, IRREVERSIBLE           | `REMOTE_CHECK` (no cache)   |

Then it runs:

1. **Layer 1 (data classification).** Regex scan of `context.action_payload` for SSN, credit-card (Luhn-validated), MRN, ICD/CPT, email, phone, DOB. Material findings on a LOW action escalate to `LOCAL_HARD_STOP` — the SDK refuses without a network call.
2. **Layer 5 (input consistency).** Required-context check (`TRANSMIT` requires `recipient_type`, `DELETE` requires `purpose_of_use`, etc.); PHI consent gate; 100KB payload-size bomb. Layer 5's `REQUEST_AGENT_CONTEXT` routes remote so the gateway emits a formal `DATA_GAP` response.
3. **Cache lookup.** Exact-input hash → recent `CheckResult` (30s TTL). Shape cache (LOW/MEDIUM only, 5min TTL).

## When LOCAL_PASS fires

All of these must be true:

- Tier is LOW (or MEDIUM with a recent matching shape-cache hit)
- Layer 1 found nothing material
- Layer 5 found nothing requiring agent context
- The action's data sensitivity stays at the same level after Layer 1's scan (no upgrade from PUBLIC→PHI)

## When LOCAL_HARD_STOP fires

The SDK refuses the action with no network call. This is the "CC# in EXPORT payload" path — Layer 1's `DATA_CLASS_MISMATCH` finding produces a `HARD_STOP` recommendation, which the SDK honors locally so the action *cannot* be retried by an agent who didn't realize the network was down.

```python
result = client.check(
    actor_id="agent-1",
    action_type="EXPORT",
    resource_type="REPORT",
    jurisdiction="US-CO",
    domains=["FINANCIAL"],
    context={
        "data_classes": ["PUBLIC"],
        "recipient_type": "EXTERNAL_THIRD_PARTY",
        "action_payload": {"body": "Card 4111 1111 1111 1111"},
    },
)
print(result.routing)  # "LOCAL_HARD_STOP"
print(result.outcome)  # "NEEDS_HUMAN_REVIEW"
```

## When REMOTE_CHECK fires

- Tier is HIGH or CRITICAL
- Layer 1 observed PCI/PHI on the payload (re-tier; route remote so the resolver applies the law)
- Layer 5 emitted `REQUEST_AGENT_CONTEXT` (route remote for the formal DATA_GAP)
- MEDIUM tier with no shape-cache hit
- Local cache miss

## Receipts on every action

Both paths produce a receipt:

- `LOCAL_PASS` → `LocalReceipt` row, batch-uploaded asynchronously to `/api/v2/receipts/batch`. Failures persist to `~/.rhetra/pending-receipts/` and retry on next flush.
- `REMOTE_CHECK` → ContextIntegrityReceipt + DecisionLog, both written synchronously by the gateway. The CheckResult includes `decision_id`, `ci_receipt_id`, and `decision_log_id`.

The audit chain stays whole regardless of routing.

## Steady-state distribution

For a typical agent workflow:

- 70-85% local pass (LOW tier, common shapes)
- 15-25% remote check (HIGH/CRITICAL or first-of-shape)
- 0-5% local hard stop

End-to-end p95 across all actions: <50ms achievable through local-first routing. The remote checks themselves run sub-250ms p95 with the synchronous-evidence write under 50ms p99.
