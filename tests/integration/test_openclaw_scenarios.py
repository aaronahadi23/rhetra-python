"""Phase 14 / Subtask J — OpenClaw integration scenarios.

OpenClaw is Aaron's WhatsApp coordinator. The salient governance
properties are pinned in tests below:

  • Outbound TRANSMIT routes REMOTE_CHECK; the gateway can BLOCK if
    the message body would leak something sensitive.
  • Outbound carrying a CC# / SSN / PHI marker LOCAL_HARD_STOPs in the
    SDK before the network call (Layer 1 catches it).
  • Inbound replays resolve LOCAL_PASS (READ + INTERNAL).
  • Sandbox file actions tag is_sandbox_copy=true so the gate's
    classifier knows it's scanning a copy.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from rhetra import BlockedError, Client
from rhetra._http import HttpClient
from rhetra.adapters.openclaw import (
    WHATSAPP_IN,
    WHATSAPP_OUT,
    OpenClawDispatcher,
)
from rhetra.runtime.precheck import _ForceRemotePrecheck

VALID_KEY = "rhetra_org_live_" + "A" * 32


def _client_force_remote(payload: dict[str, Any], status: int = 200) -> Client:
    # Phase 14.2 / Slice A — auto-stamps api_version on every response.
    from tests.conftest import stamp_v2
    stamped = stamp_v2(payload)
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=stamped)
    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="openclaw-test/0", retries=0, transport=transport,
    )
    return Client(
        api_key=VALID_KEY, _http=http, local_only=True,
        precheck=_ForceRemotePrecheck(),
    )


def _client_local_only(handler=None) -> Client:
    if handler is None:
        handler = lambda r: httpx.Response(500)
    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="openclaw-test/0", retries=0, transport=transport,
    )
    return Client(api_key=VALID_KEY, _http=http, local_only=True)


# ─── Outbound TRANSMIT — high tier, routes remote ──────────────────────────

class TestOutbound:
    def test_outbound_message_routes_remote(self) -> None:
        client = _client_force_remote({
            "outcome": "ALLOW", "decision_id": "d1", "ci_receipt_id": "r1",
            "tier": "HIGH",
        })
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        r = d.check_outbound(
            recipient_phone="+1-555-0100",
            message_body="Reminder: your appointment is tomorrow at 10am.",
            consent_status="OBTAINED",
        )
        assert r.outcome == "ALLOW"
        assert r.routing == "REMOTE_CHECK"
        client.close()

    def test_outbound_with_phi_marker_local_hard_stops(self) -> None:
        # Operator sends a message body containing a literal MRN. Layer
        # 1 catches it; LOCAL_HARD_STOP fires; no WhatsApp send.
        called: list[bool] = []
        client = _client_local_only(
            lambda req: (called.append(True), httpx.Response(500))[1],
        )
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        r = d.check_outbound(
            recipient_phone="+1-555-0100",
            message_body="Patient MRN-12345678 missed their appointment",
        )
        assert r.routing == "LOCAL_HARD_STOP"
        assert r.outcome == "NEEDS_HUMAN_REVIEW"
        assert called == []
        client.close()

    def test_gateway_block_raises_on_enforce(self) -> None:
        client = _client_force_remote({
            "outcome": "BLOCK", "decision_id": "d", "ci_receipt_id": "r",
            "findings": [{
                "code": "EXTERNAL_PHI_TRANSMIT", "severity": "CRITICAL",
                "message": "PHI flowing to non-BAA recipient",
                "recommended_gate_action": "HARD_STOP",
            }],
        })
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        r = d.check_outbound(
            recipient_phone="+1-555-0100",
            message_body="OK to ship?",
        )
        with pytest.raises(BlockedError):
            r.enforce()
        client.close()

    def test_outbound_pins_resource_type_correctly(self) -> None:
        # Pin the wire shape so the audit chain can grep all OpenClaw
        # outbounds by resource_type.
        captured: dict[str, Any] = {}

        def handler(req: httpx.Request) -> httpx.Response:
            import json
            captured.update(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={
                "outcome": "ALLOW", "decision_id": "d", "ci_receipt_id": "r",
                "api_version": "v2", "schema_version": "2026-05-01",
            })

        transport = httpx.MockTransport(handler)
        http = HttpClient(
            base_url="https://api.rhetra.io", api_key=VALID_KEY,
            user_agent="t", retries=0, transport=transport,
        )
        client = Client(
            api_key=VALID_KEY, _http=http, local_only=True,
            precheck=_ForceRemotePrecheck(),
        )
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        d.check_outbound(recipient_phone="+1-555-0100", message_body="hi")
        assert captured["resource_type"] == WHATSAPP_OUT
        assert captured["action_type"] == "TRANSMIT"
        assert captured["context"]["recipient_type"] == "EXTERNAL_THIRD_PARTY"
        client.close()


# ─── Inbound replay — LOW tier, local pass ─────────────────────────────────

class TestInboundReplay:
    def test_inbound_replay_resolves_locally(self) -> None:
        called: list[bool] = []
        client = _client_local_only(
            lambda req: (called.append(True), httpx.Response(500))[1],
        )
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        r = d.check_inbound_replay(
            sender_phone="+1-555-0001",
            message_body="ack",
        )
        assert r.outcome == "ALLOW"
        assert r.routing == "LOCAL_PASS"
        assert called == []
        client.close()

    def test_inbound_replay_emits_local_receipt(self) -> None:
        client = _client_local_only()
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        r = d.check_inbound_replay(
            sender_phone="+1-555-0001",
            message_body="thanks",
        )
        assert r.local_receipt_id is not None
        client.close()


# ─── Sandbox file actions — pin is_sandbox_copy ────────────────────────────

class TestSandboxFile:
    def test_sandbox_file_check_pins_is_sandbox_copy(self) -> None:
        captured: dict[str, Any] = {}

        def handler(req: httpx.Request) -> httpx.Response:
            import json
            captured.update(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, json={
                "outcome": "ALLOW", "decision_id": "d", "ci_receipt_id": "r",
                "api_version": "v2", "schema_version": "2026-05-01",
            })

        transport = httpx.MockTransport(handler)
        http = HttpClient(
            base_url="https://api.rhetra.io", api_key=VALID_KEY,
            user_agent="t", retries=0, transport=transport,
        )
        client = Client(
            api_key=VALID_KEY, _http=http, local_only=True,
            precheck=_ForceRemotePrecheck(),
        )
        d = OpenClawDispatcher(client=client, actor_id="openclaw-1")
        d.check_sandbox_file_action(
            action_type="WRITE",
            sandbox_path="/sandbox/copies/abc123/notes.md",
        )
        assert captured["context"]["is_sandbox_copy"] is True
        assert captured["resource_type"] == "SANDBOX_FILE"
        client.close()
