# Rhetra Python SDK

> **Alpha — API may change.** This release exists to validate the integration loop with four internal customers (Hermes, Claude Code, OpenClaw, the rhetra-compliance engine itself) before the first external pilot. Public stable (`0.1.0` without `--pre`) ships in Phase 14B.

Rhetra is a durable-governance layer for autonomous agents. The SDK runs **in-process** alongside your agent runtime, classifies action criticality on the fly, handles low-risk actions locally in <5ms, and routes material/high-risk actions to the hosted gateway with synchronous durable evidence (ContextIntegrityReceipt + DecisionLog + RFC 3161 timestamp) attached to every decision.

---

## Install

```bash
# This release is alpha. The --pre flag is required.
pip install --pre rhetra
```

Or pin the exact alpha:

```bash
pip install rhetra==0.1.0a1
```

For development against the staging gateway, you can also pull from TestPyPI:

```bash
pip install -i https://test.pypi.org/simple/ rhetra==0.1.0a1
```

---

## Quickstart

```python
import rhetra

client = rhetra.Client(api_key="rhetra_org_live_xxxxxxxx")

result = client.check(
    actor_id="agent-1",
    action_type="TRANSMIT",
    resource_type="EMAIL",
    resource_id="msg-789",
    jurisdiction="US-CO",
    domains=["HEALTHCARE"],
    context={
        "data_classes": ["PHI"],
        "purpose_of_use": "TREATMENT",
        "recipient_type": "EXTERNAL_THIRD_PARTY",
    },
)

if result.outcome == "ALLOW":
    send_email(...)
elif result.outcome == "BLOCK":
    raise RuntimeError(f"Blocked: {result.findings[0].message}")
elif result.outcome == "DATA_GAP":
    # Resubmit with the listed context_requests filled in.
    ...
```

Or with the imperative `enforce()` helper:

```python
client.check(...).enforce()  # raises BlockedError / DataGapError / ...
```

Async:

```python
import asyncio
import rhetra

async def main():
    async with rhetra.AsyncClient(api_key="rhetra_org_live_xxxxxxxx") as client:
        result = await client.check(
            actor_id="agent-1",
            action_type="READ",
            resource_type="PATIENT_RECORD",
            jurisdiction="US-CO",
            domains=["HEALTHCARE"],
        )
        print(result.outcome)

asyncio.run(main())
```

---

## What's in 0.1.0a1

The 0.1.0a1 release ships the SDK contract surface — types, exceptions, and a working `check` flow that round-trips to the hosted gateway. Two-tier local routing (LOW-criticality actions resolving in-process without a network call), the MCP server, and the LangGraph adapter ship in the upcoming 0.1.0a2 / a3 alphas.

| Subsystem            | 0.1.0a1 | Lands in |
|----------------------|---------|----------|
| Types + exceptions   | ✓       | —        |
| Sync + Async client  | ✓ (remote-only) | — |
| `enforce()` / context-manager / decorator | ✓ | — |
| Two-tier local runtime (Layer 1+5, exact cache, classifier) | — | 0.1.0a2 |
| Local receipt batcher | — | 0.1.0a2 |
| `rhetra-mcp` server   | — | 0.1.0a3 |
| LangGraph guard node  | — | 0.1.0a3 |

---

## License

Apache 2.0 — see [LICENSE](LICENSE).
