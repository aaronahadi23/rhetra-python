# Rhetra

> **Alpha — API may change.** Public stable (`0.1.0` without `--pre`) ships in Phase 14B after the first external customer integrates successfully.

Rhetra is a durable-governance layer for autonomous agents. Every agent action either resolves locally in <5ms or round-trips to the hosted gateway, where a deterministic resolver produces a binding decision with an attached audit chain (ContextIntegrityReceipt + DecisionLog + RFC 3161 timestamp).

## What's in here

- **[Quickstart](quickstart.md)** — 10-minute Python integration against `staging.api.rhetra.io`.
- **[Two-tier runtime](two-tier-runtime.md)** — how local pass works, when it does and doesn't fire.
- **[Outcome semantics](reference/outcomes.md)** — what each of the canonical six means and how to handle.
- **[Action types reference](reference/action-types.md)** — full enumeration; verb / resource / criticality matrix.
- **[Authentication](authentication.md)** — opaque keys, scope, environment, rotation.
- **[API reference](reference/api.md)** — `/api/v2/check`, `/api/v2/classify`, `/api/v2/receipts/batch`, `/api/v2/api-keys`.
- **Adapters** — [LangGraph](adapters/langgraph.md), [MCP](adapters/mcp.md), [OpenClaw](adapters/openclaw.md).
- **[Internal customer case studies](case-studies.md)** — Hermes, Claude Code (engine self-governance), OpenClaw.

## Outcome at a glance

| Outcome              | Meaning                                                                   | What to do                                          |
|----------------------|---------------------------------------------------------------------------|-----------------------------------------------------|
| `ALLOW`              | Action permitted as-is.                                                   | Proceed.                                            |
| `MODIFY`             | Action permitted with the modifications attached.                         | Apply modifications, then proceed (caller's call). |
| `BLOCK`              | Action prohibited by the corpus.                                          | Do not proceed; surface findings to the operator. |
| `DATA_GAP`           | Resolver needs the listed context fields before it can decide.            | Resubmit with `context_requests` filled in.         |
| `NEEDS_HUMAN_REVIEW` | CI gate hard-stopped or resolver requires escalation.                     | Block; route to a human review queue.               |
| `INDETERMINATE`      | The legal question itself is unresolved on the available evidence.        | Block; route to a human; request more facts.        |

The SDK's `result.enforce()` raises a typed exception for each non-actionable outcome. See [outcome semantics](reference/outcomes.md).

## Audit chain

Every remote check produces three durable artifacts before the response returns:

1. **ContextIntegrityReceipt** — what the gate observed (data classes, actor identity, workflow context, input consistency). Always written.
2. **DecisionLog** — the deterministic decision artifact: input hash, output hash, ruleIds, citations, corpus snapshot hash, latency.
3. **RFC 3161 timestamp** — issued asynchronously and anchored against the DecisionLog id.

Synchronous evidence is invariant 45. If the durable write fails, the gateway returns 503 — the SDK turns that into `DurableEvidenceWriteError`. There is no path through the system where an `ALLOW` is emitted without a paired DecisionLog row.
