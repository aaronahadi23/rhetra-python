"""Phase 14.2 / Slice A — wire contract version validation.

The SDK pins api_version="v2". Responses with a different version (or
missing the field entirely) raise RhetraVersionMismatch. This is the
SDK<>engine compatibility contract — bumping the engine major forces
an SDK upgrade rather than letting consumers receive new shapes
silently.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from rhetra import Client, RhetraVersionMismatch
from rhetra._http import HttpClient
from rhetra.runtime.precheck import _ForceRemotePrecheck

VALID_KEY = "rhetra_org_live_" + "A" * 32


def _client_returning(payload: dict[str, Any]) -> Client:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)
    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="t", retries=0, transport=transport,
    )
    return Client(
        api_key=VALID_KEY, _http=http,
        precheck=_ForceRemotePrecheck(), local_only=True,
    )


CHECK_KWARGS: dict[str, Any] = dict(
    actor_id="a", action_type="READ", resource_type="x",
    jurisdiction="US-CO", domains=["HEALTHCARE"],
)


class TestVersionMismatch:
    def test_unknown_major_version_raises(self) -> None:
        # Hypothetical future major version that this SDK build doesn't
        # know how to interpret.
        client = _client_returning({
            "outcome": "ALLOW",
            "decision_id": "d", "ci_receipt_id": "r",
            "api_version": "v3",
            "schema_version": "2027-01-01",
        })
        with pytest.raises(RhetraVersionMismatch) as exc_info:
            client.check(**CHECK_KWARGS)
        assert exc_info.value.received_version == "v3"
        assert exc_info.value.supported_version == "v2"
        client.close()

    def test_missing_api_version_raises(self) -> None:
        # Pre-14.2 server response — missing the stamp entirely.
        client = _client_returning({
            "outcome": "ALLOW",
            "decision_id": "d", "ci_receipt_id": "r",
        })
        with pytest.raises(RhetraVersionMismatch) as exc_info:
            client.check(**CHECK_KWARGS)
        assert exc_info.value.received_version == "<missing>"
        client.close()

    def test_correct_version_passes(self) -> None:
        client = _client_returning({
            "outcome": "ALLOW",
            "decision_id": "d", "ci_receipt_id": "r",
            "api_version": "v2",
            "schema_version": "2026-05-01",
        })
        result = client.check(**CHECK_KWARGS)
        assert result.outcome == "ALLOW"
        assert result.api_version == "v2"
        client.close()
