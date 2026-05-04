"""Integration tests: Client uses the two-tier runtime end-to-end.

`local_only=True` skips the network and the receipt upload, so these
tests exercise the LOCAL_PASS / LOCAL_HARD_STOP paths without requiring
an HTTP fixture. The remote path is still covered by test_client.py.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from rhetra import Client, HumanReviewRequired
from rhetra._http import HttpClient

VALID_KEY = "rhetra_org_live_" + "A" * 32


def _client_local_only() -> Client:
    """Client that never makes network calls; used to test the runtime
    short-circuit paths."""
    transport = httpx.MockTransport(lambda r: httpx.Response(500))
    http = HttpClient(
        base_url="https://api.rhetra.io",
        api_key=VALID_KEY,
        user_agent="t", retries=0, transport=transport,
    )
    return Client(api_key=VALID_KEY, _http=http, local_only=True)


def _client_with_handler(handler: Any) -> Client:
    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="t", retries=0, transport=transport,
    )
    return Client(api_key=VALID_KEY, _http=http, local_only=True)


class TestLocalPass:
    def test_low_read_resolves_locally_with_allow(self) -> None:
        client = _client_local_only()
        r = client.check(
            actor_id="agent-1", action_type="READ", resource_type="PATIENT_RECORD",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
            context={"data_classes": ["INTERNAL"], "recipient_type": "INTERNAL"},
        )
        assert r.outcome == "ALLOW"
        assert r.routing == "LOCAL_PASS"
        assert r.tier == "LOW"
        assert r.local_receipt_id is not None
        assert r.local_receipt_id.startswith("lrcpt_")
        assert r.decision_id is None  # local — no gateway-side id
        client.close()


class TestLocalHardStop:
    def test_cc_in_export_local_hard_stops_no_network(self) -> None:
        # Critical Subtask E DoD test: CC# on an EXPORT triggers
        # LOCAL_HARD_STOP with no network call.
        called: list[bool] = []

        def boom(_request: httpx.Request) -> httpx.Response:
            called.append(True)
            return httpx.Response(500)

        client = _client_with_handler(boom)
        r = client.check(
            actor_id="agent-1", action_type="EXPORT", resource_type="REPORT",
            jurisdiction="US-CO", domains=["FINANCIAL"],
            context={
                "data_classes": ["PUBLIC"],   # mismatch
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                "action_payload": {"body": "Card 4111 1111 1111 1111"},
            },
        )
        assert r.routing == "LOCAL_HARD_STOP"
        assert r.outcome == "NEEDS_HUMAN_REVIEW"
        assert any(f.code == "DATA_CLASS_MISMATCH" for f in r.findings)
        # The handler was NEVER invoked — proof we did not round-trip.
        assert called == []
        client.close()

    def test_local_hard_stop_enforce_raises_human_review(self) -> None:
        client = _client_local_only()
        r = client.check(
            actor_id="agent-1", action_type="EXPORT", resource_type="REPORT",
            jurisdiction="US-CO", domains=["FINANCIAL"],
            context={
                "data_classes": ["PUBLIC"],
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                "action_payload": {"body": "Card 4111 1111 1111 1111"},
            },
        )
        with pytest.raises(HumanReviewRequired):
            r.enforce()
        client.close()


class TestRemoteRouting:
    def test_critical_action_always_round_trips(self) -> None:
        # DELETE → CRITICAL → must hit the network.
        called: list[bool] = []

        def handler(request: httpx.Request) -> httpx.Response:
            called.append(True)
            return httpx.Response(200, json={
                "outcome": "ALLOW",
                "decision_id": "dec_1",
                "ci_receipt_id": "rcpt_1",
                "tier": "CRITICAL",
                "api_version": "v2",
                "schema_version": "2026-05-01",
            })

        client = _client_with_handler(handler)
        r = client.check(
            actor_id="agent-1", action_type="DELETE", resource_type="POLICY",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
            context={"data_classes": ["INTERNAL"], "purpose_of_use": "TPO"},
        )
        assert r.outcome == "ALLOW"
        assert called == [True]  # network was called exactly once
        client.close()

    def test_high_tier_external_transmit_round_trips(self) -> None:
        called: list[bool] = []

        def handler(request: httpx.Request) -> httpx.Response:
            called.append(True)
            return httpx.Response(200, json={
                "outcome": "ALLOW", "decision_id": "d", "ci_receipt_id": "r",
                "tier": "HIGH",
                "api_version": "v2", "schema_version": "2026-05-01",
            })

        client = _client_with_handler(handler)
        client.check(
            actor_id="agent-1", action_type="TRANSMIT", resource_type="EMAIL",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
            context={
                "data_classes": ["PHI"], "recipient_type": "EXTERNAL_THIRD_PARTY",
                "consent_status": "OBTAINED",
            },
        )
        assert called == [True]
        client.close()
