# Quickstart

10-minute Python integration. Targets `staging.api.rhetra.io` so you can experiment without affecting production receipts.

## 1. Install

```bash
pip install --pre rhetra
```

This pulls `0.1.0a1` from PyPI. The `--pre` flag is required while we're in alpha.

If you want to integrate the MCP server (Claude Code, Cursor, Hermes) too:

```bash
pip install --pre 'rhetra[mcp]'
```

## 2. Get an API key

For the alpha, ask Aaron directly — keys are minted via `scripts/provision-bootstrap-key.ts` on the droplet. Phase 14B ships a self-serve console.

Format: `rhetra_org_live_xxxxxxxxxx` (32 url-safe base64 characters of entropy after the prefix).

```bash
export RHETRA_API_KEY="rhetra_org_live_..."
export RHETRA_BASE_URL="https://staging.api.rhetra.io"
```

## 3. Make your first check

```python
import os
import rhetra

with rhetra.Client(
    api_key=os.environ["RHETRA_API_KEY"],
    base_url=os.environ["RHETRA_BASE_URL"],
) as client:
    result = client.check(
        actor_id="quickstart-agent-1",
        action_type="READ",
        resource_type="PATIENT_RECORD",
        jurisdiction="US-CO",
        domains=["HEALTHCARE"],
        context={
            "data_classes": ["INTERNAL"],
            "purpose_of_use": "TREATMENT",
            "recipient_type": "INTERNAL",
        },
    )
    print(result.outcome)         # "ALLOW"
    print(result.routing)         # "LOCAL_PASS" (under 5ms; never hit the network)
    print(result.local_receipt_id) # "lrcpt_..."
```

That call resolved locally — `READ + INTERNAL + INTERNAL recipient` is LOW tier and the SDK never round-trips.

## 4. A material check

```python
result = client.check(
    actor_id="quickstart-agent-1",
    action_type="TRANSMIT",
    resource_type="EMAIL",
    resource_id="msg-789",
    jurisdiction="US-CO",
    domains=["HEALTHCARE"],
    context={
        "data_classes": ["PHI"],
        "purpose_of_use": "TREATMENT",
        "recipient_type": "EXTERNAL_THIRD_PARTY",
        "consent_status": "OBTAINED",
    },
)
print(result.outcome)         # depends on the corpus
print(result.routing)         # "REMOTE_CHECK"
print(result.decision_id)     # "dec_..."
print(result.ci_receipt_id)   # "rcpt_..."
print(result.decision_log_id) # "dlog_..."
```

This one hits the gateway. The gateway runs the full CI gate + resolver, writes ContextIntegrityReceipt + DecisionLog synchronously, and returns the verdict.

## 5. Enforce the outcome

The SDK doesn't auto-block. You decide whether to proceed.

```python
try:
    result.enforce()
except rhetra.BlockedError as e:
    print("Blocked:", e.findings[0].message)
    return
except rhetra.DataGapError as e:
    print("Need more context:", e.missing_fields)
    return  # ask the operator, then retry with the fields filled in
except rhetra.HumanReviewRequired as e:
    print("Needs human review:", e.result.reason)
    return

# We got here → outcome was ALLOW or MODIFY.
send_email(...)
```

Or use `guard_action()` as a context manager:

```python
with client.guard_action(
    actor_id="agent-1",
    action_type="TRANSMIT",
    resource_type="EMAIL",
    jurisdiction="US-CO",
    domains=["HEALTHCARE"],
    context={...},
):
    send_email(...)
# Raises BlockedError / DataGapError / HumanReviewRequired before send_email runs
# if outcome is not ALLOW or MODIFY.
```

## 6. What happens when Rhetra is down

By default, network failures **raise**. They do NOT return a synthetic `INDETERMINATE` — network failure is not legal indeterminacy.

```python
client = rhetra.Client(
    api_key=os.environ["RHETRA_API_KEY"],
    unavailable_policy="raise",  # default
)

try:
    client.check(...)
except rhetra.RhetraUnavailableError:
    # Retry, or surface to the operator
    ...
```

Other policies (use sparingly):

- `unavailable_policy="block"` — synthesize a synthetic BLOCK on network failure. Fail-closed by policy.
- `unavailable_policy="allow_dev_only"` — synthesize a synthetic ALLOW with a warning. Refuses to run if `RHETRA_ENV=production`.

## Next

- **[Two-tier runtime](two-tier-runtime.md)** — when local pass fires.
- **[Outcome semantics](reference/outcomes.md)** — every outcome, every error, full handling matrix.
- **[Adapters](adapters/langgraph.md)** — drop-in for LangGraph, MCP, OpenClaw.
