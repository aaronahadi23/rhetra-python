"""Phase 14.2 / Slice A — idempotency-key SDK tests.

Pins:
  • Default behavior generates a UUIDv4 X-Rhetra-Idempotency-Key per call.
  • Caller-supplied idempotency_key is used verbatim.
  • Same idempotency key flows through every retry attempt.
  • Different check() calls get different default keys.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from rhetra import Client
from rhetra._http import HttpClient
from rhetra.runtime.precheck import _ForceRemotePrecheck

VALID_KEY = "rhetra_org_live_" + "A" * 32

UUIDV4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

ALLOW_PAYLOAD = {
    "outcome": "ALLOW",
    "decision_id": "d-allow",
    "ci_receipt_id": "rcpt",
    "api_version": "v2",
    "schema_version": "2026-05-01",
}


def _client_with_capture(
    captured: list[str | None],
    *,
    failures_first: int = 0,
) -> Client:
    """Build a Client that records the X-Rhetra-Idempotency-Key header
    on every request. Optionally fail the first N attempts with 503 so
    the SDK retries and we can verify the key is preserved."""
    state = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        captured.append(req.headers.get("x-rhetra-idempotency-key"))
        state["calls"] += 1
        if state["calls"] <= failures_first:
            return httpx.Response(503, json={"error": "transient"})
        return httpx.Response(200, json=ALLOW_PAYLOAD)

    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io",
        api_key=VALID_KEY,
        user_agent="t",
        retries=3,
        transport=transport,
    )
    return Client(
        api_key=VALID_KEY, _http=http,
        precheck=_ForceRemotePrecheck(),
        local_only=True,
    )


CHECK_KWARGS: dict[str, Any] = dict(
    actor_id="a", action_type="READ", resource_type="x",
    jurisdiction="US-CO", domains=["HEALTHCARE"],
)


class TestIdempotencyDefault:
    def test_default_key_is_uuidv4(self) -> None:
        captured: list[str | None] = []
        client = _client_with_capture(captured)
        client.check(**CHECK_KWARGS)
        assert len(captured) == 1
        assert captured[0] is not None
        assert UUIDV4_RE.match(captured[0]) is not None
        client.close()

    def test_two_calls_get_distinct_default_keys(self) -> None:
        captured: list[str | None] = []
        client = _client_with_capture(captured)
        client.check(**CHECK_KWARGS)
        client.check(**CHECK_KWARGS)
        assert len(captured) == 2
        assert captured[0] != captured[1]
        client.close()


class TestIdempotencyOverride:
    def test_caller_supplied_key_is_used_verbatim(self) -> None:
        captured: list[str | None] = []
        client = _client_with_capture(captured)
        client.check(idempotency_key="caller-pinned-abc", **CHECK_KWARGS)
        assert captured == ["caller-pinned-abc"]
        client.close()


class TestIdempotencyAcrossRetries:
    def test_same_key_flows_through_503_retries(self) -> None:
        """The engine deduplicates on (orgId, key); the SDK MUST use the
        same X-Rhetra-Idempotency-Key on every retry so a flaky network
        produces exactly one DecisionLog row."""
        captured: list[str | None] = []
        client = _client_with_capture(captured, failures_first=2)
        client.check(idempotency_key="stable", **CHECK_KWARGS)
        # Initial attempt + 2 retries = 3 calls.
        assert len(captured) == 3
        assert captured == ["stable", "stable", "stable"]
        client.close()

    def test_default_key_also_preserved_across_retries(self) -> None:
        """Caller didn't pin a key — the SDK-generated UUID still
        flows through every retry."""
        captured: list[str | None] = []
        client = _client_with_capture(captured, failures_first=1)
        client.check(**CHECK_KWARGS)
        assert len(captured) == 2
        # Same UUID on both attempts.
        assert captured[0] == captured[1]
        assert UUIDV4_RE.match(captured[0] or "") is not None
        client.close()
