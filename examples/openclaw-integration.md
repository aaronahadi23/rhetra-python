# OpenClaw Rhetra integration

OpenClaw is Aaron's WhatsApp-connected coordinator. Every tool dispatch routes through Rhetra via the custom adapter at `rhetra.adapters.openclaw`.

## Install

```bash
pip install --pre rhetra
```

## Wire into OpenClaw's tool dispatcher

```python
from rhetra import Client
from rhetra.adapters.openclaw import OpenClawDispatcher

# At process startup (one Client per OpenClaw process):
rhetra_client = Client(api_key=os.environ["RHETRA_API_KEY"])
dispatcher = OpenClawDispatcher(
    client=rhetra_client,
    actor_id="openclaw-prod",
    organization_id="org_aaron",
    default_jurisdiction="US",
    default_domains=("OPERATIONS", "INTERNAL"),
)

# Outbound — every WhatsApp message goes through here BEFORE send:
def send_whatsapp(phone: str, body: str) -> None:
    result = dispatcher.check_outbound(
        recipient_phone=phone,
        message_body=body,
        consent_status="OBTAINED",   # pin if you have it
    )
    result.enforce()                 # raises BlockedError on BLOCK
    whatsapp_client.send(phone, body)

# Inbound replay — recorded for evidence completeness:
def on_inbound(phone: str, body: str) -> None:
    dispatcher.check_inbound_replay(sender_phone=phone, message_body=body)
    coordinator_dispatch(phone, body)

# Sandbox file actions — pin is_sandbox_copy=true:
def edit_sandbox_file(path: str, content: str) -> None:
    dispatcher.check_sandbox_file_action(
        action_type="WRITE",
        sandbox_path=path,
        action_payload={"path": path, "content_size": len(content)},
    ).enforce()
    write_file(path, content)
```

## Key invariants (pinned by the adapter)

- **Outbound = TRANSMIT + EXTERNAL_THIRD_PARTY → HIGH tier.** Always remote-checked. Layer 1 scans the message body locally before the network call; a CC#, MRN, or SSN trips `LOCAL_HARD_STOP` with no round-trip.
- **Inbound = READ + INTERNAL → LOW tier.** Resolves locally in <5ms; a `LocalReceipt` row is batch-uploaded.
- **Sandbox file = `is_sandbox_copy: true`.** The gate's data classifier honors the flag — without it, the classifier would re-scan the original path on disk and falsely trip TRADE_SECRET / PRIVILEGED labels.

## Tests

`tests/integration/test_openclaw_scenarios.py` covers the four canonical paths. Wire it into OpenClaw's CI by importing and running.
