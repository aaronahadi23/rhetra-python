# OpenClaw adapter

OpenClaw is a WhatsApp-connected coordinator agent. The adapter pins three structured-action shapes for OpenClaw's call patterns.

## Install

```bash
pip install --pre rhetra
```

## Wire into OpenClaw's tool dispatcher

```python
from rhetra import Client
from rhetra.adapters.openclaw import OpenClawDispatcher

rhetra_client = Client(api_key=os.environ["RHETRA_API_KEY"])
dispatcher = OpenClawDispatcher(
    client=rhetra_client,
    actor_id="openclaw-prod",
    organization_id="org_aaron",
    default_jurisdiction="US",
    default_domains=("OPERATIONS", "INTERNAL"),
)

# Outbound: every WhatsApp message before send
def send_whatsapp(phone: str, body: str) -> None:
    dispatcher.check_outbound(
        recipient_phone=phone,
        message_body=body,
        consent_status="OBTAINED",
    ).enforce()
    whatsapp_client.send(phone, body)

# Inbound: replay-only READ for evidence completeness
def on_inbound(phone: str, body: str) -> None:
    dispatcher.check_inbound_replay(
        sender_phone=phone, message_body=body,
    )
    coordinator_dispatch(phone, body)

# Sandbox file actions: pin is_sandbox_copy=true
def edit_sandbox_file(path: str, content: str) -> None:
    dispatcher.check_sandbox_file_action(
        action_type="WRITE",
        sandbox_path=path,
    ).enforce()
    write_file(path, content)
```

## Pinned invariants

- **Outbound = TRANSMIT + EXTERNAL_THIRD_PARTY → HIGH tier.** Always remote-checked. Layer 1 catches PHI/PCI/SSN in the message body locally before the network call — `LOCAL_HARD_STOP` with no round-trip.
- **Inbound = READ + INTERNAL → LOW tier.** Resolves locally in <5ms; a `LocalReceipt` row is batch-uploaded.
- **Sandbox file = `is_sandbox_copy: true`** in the context bag. Without it, the gate's classifier would re-scan the original on-disk path and trip false-positive PRIVILEGED / TRADE_SECRET labels.

## Async

`AsyncOpenClawDispatcher` is the async counterpart with the same call shapes.
