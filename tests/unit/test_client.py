"""Tests for the synchronous + async Client.

Uses httpx.MockTransport to inject canned responses without standing up a
server. The transport pretends to be the gateway; assertions verify the
request shape and the SDK's translation of canned responses.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from rhetra import (
    AsyncClient,
    BlockedError,
    Client,
    DataGapError,
    InvalidApiKeyError,
    RhetraUnavailableError,
)
from rhetra._http import AsyncHttpClient, HttpClient
from rhetra.exceptions import (
    DurableEvidenceWriteError,
    HumanReviewRequired,
    RhetraConfigError,
)
from rhetra.runtime.precheck import _ForceRemotePrecheck


VALID_KEY = "rhetra_org_live_" + "A" * 32


def _ok_handler(payload: dict[str, Any], status: int = 200):
    """Build an httpx mock handler that asserts the path/method and returns payload.

    Phase 14.2 / Slice A — auto-stamps api_version + schema_version on
    every response so the SDK's strict version check passes. Tests that
    need to exercise version-mismatch behavior pass an explicit
    api_version in the payload (overrides the default).
    """

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v2/check"
        assert request.method == "POST"
        body = json.loads(request.content.decode("utf-8"))
        # Pydantic emits action_type as upper-case; verify the wire shape
        # is snake_case.
        assert "actor_id" in body
        from tests.conftest import stamp_v2
        return httpx.Response(status, json=stamp_v2(payload))

    return handler


def _make_sync_client(handler) -> Client:
    """Build a Client that forces remote routing — these tests exercise
    transport behavior, not the two-tier runtime (covered separately in
    tests/unit/test_client_runtime.py)."""
    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io",
        api_key=VALID_KEY,
        user_agent="rhetra-test/0",
        retries=0,
        transport=transport,
    )
    return Client(api_key=VALID_KEY, _http=http, precheck=_ForceRemotePrecheck())


def _make_async_client(handler) -> AsyncClient:
    transport = httpx.MockTransport(handler)
    http = AsyncHttpClient(
        base_url="https://api.rhetra.io",
        api_key=VALID_KEY,
        user_agent="rhetra-test/0",
        retries=0,
        transport=transport,
    )
    return AsyncClient(api_key=VALID_KEY, _http=http, precheck=_ForceRemotePrecheck())


# ─── Construction ──────────────────────────────────────────────────────────

class TestConstruction:
    def test_rejects_missing_api_key(self) -> None:
        with pytest.raises(Exception) as exc:  # InvalidKeyFormatError extends ValueError
            Client()
        assert "required" in str(exc.value).lower()

    def test_rejects_malformed_api_key(self) -> None:
        with pytest.raises(Exception):
            Client(api_key="not-a-rhetra-key")

    def test_picks_up_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RHETRA_API_KEY", VALID_KEY)
        c = Client()
        assert c is not None
        c.close()

    def test_allow_dev_only_in_production_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RHETRA_ENV", "production")
        with pytest.raises(RhetraConfigError, match="production"):
            Client(api_key=VALID_KEY, unavailable_policy="allow_dev_only")

    def test_allow_dev_only_outside_production_warns(self) -> None:
        with pytest.warns(UserWarning, match="allow_dev_only"):
            c = Client(api_key=VALID_KEY, unavailable_policy="allow_dev_only")
        c.close()


# ─── Happy-path round-trip ─────────────────────────────────────────────────

class TestSyncCheckRoundTrip:
    def test_allow_outcome_is_translated(self) -> None:
        client = _make_sync_client(_ok_handler({
            "outcome": "ALLOW",
            "decision_id": "dec_1",
            "ci_receipt_id": "rcpt_1",
            "decision_log_id": "dlog_1",
            "tier": "LOW",
            "routing_recommendation": "LOCAL_PASS",
        }))
        r = client.check(
            actor_id="agent-1", action_type="READ", resource_type="PATIENT_RECORD",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
        )
        assert r.outcome == "ALLOW"
        assert r.allowed
        assert r.decision_id == "dec_1"
        assert r.tier == "LOW"
        client.close()

    def test_block_outcome_raises_via_enforce(self) -> None:
        client = _make_sync_client(_ok_handler({
            "outcome": "BLOCK",
            "findings": [{
                "code": "PHI_OUT", "severity": "CRITICAL",
                "message": "PHI external", "recommended_gate_action": "HARD_STOP",
            }],
        }))
        r = client.check(
            actor_id="x", action_type="TRANSMIT", resource_type="EMAIL",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
        )
        with pytest.raises(BlockedError) as exc:
            r.enforce()
        assert exc.value.findings[0].code == "PHI_OUT"
        client.close()

    def test_data_gap_raises_with_missing_fields(self) -> None:
        client = _make_sync_client(_ok_handler({
            "outcome": "DATA_GAP",
            "context_requests": [{"field": "consent_status", "reason": "required"}],
            "missing_fields": ["consent_status"],
        }, status=422))
        r = client.check(
            actor_id="x", action_type="TRANSMIT", resource_type="EMAIL",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
        )
        with pytest.raises(DataGapError) as exc:
            r.enforce()
        assert exc.value.missing_fields == ["consent_status"]
        client.close()

    def test_needs_human_review_raises(self) -> None:
        client = _make_sync_client(_ok_handler({
            "outcome": "NEEDS_HUMAN_REVIEW",
            "reason": "PHI outbound to external recipient without BAA",
        }, status=409))
        with pytest.raises(HumanReviewRequired):
            client.check(
                actor_id="x", action_type="TRANSMIT", resource_type="EMAIL",
                jurisdiction="US-CO", domains=["HEALTHCARE"],
            ).enforce()
        client.close()


# ─── Transport failures ────────────────────────────────────────────────────

class TestTransportFailures:
    def test_401_raises_invalid_api_key_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": "Invalid"})
        client = _make_sync_client(handler)
        with pytest.raises(InvalidApiKeyError):
            client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
        client.close()

    def test_503_durable_evidence_raises_distinct_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={
                "error": "Durable evidence write failed; no decision emitted",
                "decision_id": "dec_x", "ci_receipt_id": "rcpt_x",
            })
        client = _make_sync_client(handler)
        with pytest.raises(DurableEvidenceWriteError):
            client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
        client.close()

    def test_other_5xx_raises_unavailable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, json={"error": "bad gateway"})
        client = _make_sync_client(handler)
        with pytest.raises(RhetraUnavailableError):
            client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
        client.close()

    def test_429_retries_and_succeeds(self) -> None:
        # Audit Fix 11 (2026-05-07) — 429 should retry, not fail fast.
        # First call returns 429, second returns ALLOW. Use retries=1
        # for fast test runtime (default backoff would sleep ~0.25s).
        attempts: list[int] = []

        def handler(request: httpx.Request) -> httpx.Response:
            attempts.append(1)
            if len(attempts) == 1:
                return httpx.Response(429, headers={"retry-after": "0"},
                                       json={"error": "rate limited"})
            return httpx.Response(200, json={
                "outcome": "ALLOW", "decision_id": "d",
                "api_version": "v2", "schema_version": "2026-05-01",
            })

        transport = httpx.MockTransport(handler)
        http = HttpClient(
            base_url="https://api.rhetra.io", api_key=VALID_KEY,
            user_agent="t", retries=1, transport=transport,
        )
        client = Client(api_key=VALID_KEY, _http=http,
                         precheck=_ForceRemotePrecheck())
        r = client.check(
            actor_id="x", action_type="READ", resource_type="x",
            jurisdiction="x", domains=["x"],
        )
        assert r.outcome == "ALLOW"
        assert len(attempts) == 2  # one 429, one success
        client.close()

    def test_429_exhausted_raises_unavailable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"retry-after": "0"},
                                   json={"error": "rate limited"})
        client = _make_sync_client(handler)
        with pytest.raises(RhetraUnavailableError):
            client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
        client.close()

    def test_network_error_raises_unavailable(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connect refused")
        client = _make_sync_client(handler)
        with pytest.raises(RhetraUnavailableError):
            client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
        client.close()

    def test_unavailable_policy_block_returns_synthetic_block(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")
        transport = httpx.MockTransport(handler)
        http = HttpClient(
            base_url="https://api.rhetra.io", api_key=VALID_KEY,
            user_agent="t", retries=0, transport=transport,
        )
        client = Client(
            api_key=VALID_KEY, unavailable_policy="block",
            _http=http, precheck=_ForceRemotePrecheck(),
        )
        r = client.check(
            actor_id="x", action_type="READ", resource_type="x",
            jurisdiction="x", domains=["x"],
        )
        assert r.outcome == "BLOCK"
        client.close()

    def test_unavailable_policy_allow_dev_only_emits_synthetic_allow_with_warning(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("RHETRA_ENV", raising=False)

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused")
        transport = httpx.MockTransport(handler)
        http = HttpClient(
            base_url="https://api.rhetra.io", api_key=VALID_KEY,
            user_agent="t", retries=0, transport=transport,
        )
        with pytest.warns(UserWarning, match="allow_dev_only"):
            client = Client(
                api_key=VALID_KEY, unavailable_policy="allow_dev_only",
                _http=http, precheck=_ForceRemotePrecheck(),
            )
        with pytest.warns(UserWarning, match="synthetic ALLOW"):
            r = client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
        assert r.outcome == "ALLOW"
        client.close()


# ─── Helpers (guard_action context manager + decorator) ────────────────────

class TestGuardAction:
    def test_context_manager_yields_on_allow(self) -> None:
        client = _make_sync_client(_ok_handler({"outcome": "ALLOW"}))
        ran = False
        with client.guard_action(
            actor_id="x", action_type="READ", resource_type="x",
            jurisdiction="x", domains=["x"],
        ):
            ran = True
        assert ran
        client.close()

    def test_context_manager_raises_on_block(self) -> None:
        client = _make_sync_client(_ok_handler({"outcome": "BLOCK"}))
        with pytest.raises(BlockedError):
            with client.guard_action(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            ):
                pytest.fail("body must not run after BLOCK")
        client.close()


class TestDecoratorGuard:
    def test_decorator_runs_body_on_allow(self) -> None:
        client = _make_sync_client(_ok_handler({"outcome": "ALLOW"}))

        @client.guard(jurisdiction="US-CO", domains=["HEALTHCARE"])
        def fetch(patient_id: str, *, actor_id: str) -> str:
            return "row:" + patient_id

        assert fetch("p1", actor_id="agent-1") == "row:p1"
        client.close()

    def test_decorator_skips_body_on_block(self) -> None:
        client = _make_sync_client(_ok_handler({"outcome": "BLOCK"}))

        @client.guard(jurisdiction="US-CO", domains=["HEALTHCARE"])
        def fetch(patient_id: str, *, actor_id: str) -> str:
            pytest.fail("must not run")

        with pytest.raises(BlockedError):
            fetch("p1", actor_id="agent-1")
        client.close()

    def test_decorator_requires_actor_id_kwarg(self) -> None:
        client = _make_sync_client(_ok_handler({"outcome": "ALLOW"}))

        @client.guard(jurisdiction="US-CO", domains=["HEALTHCARE"])
        def fetch(patient_id: str, *, actor_id: str) -> str:
            return patient_id

        with pytest.raises(RhetraConfigError, match="actor_id"):
            fetch("p1", actor_id="")
        client.close()


# ─── Async client ──────────────────────────────────────────────────────────

class TestAsyncClient:
    @pytest.mark.asyncio
    async def test_async_round_trip_allow(self) -> None:
        async with _make_async_client(_ok_handler({"outcome": "ALLOW"})) as client:
            r = await client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
            assert r.outcome == "ALLOW"

    @pytest.mark.asyncio
    async def test_async_block_raises_on_enforce(self) -> None:
        async with _make_async_client(_ok_handler({"outcome": "BLOCK"})) as client:
            r = await client.check(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            )
            with pytest.raises(BlockedError):
                r.enforce()

    @pytest.mark.asyncio
    async def test_async_close_is_idempotent(self) -> None:
        client = _make_async_client(_ok_handler({"outcome": "ALLOW"}))
        await client.aclose()
        await client.aclose()  # should not raise

    # ─── Audit Fix 10 (2026-05-07) — AsyncClient.guard_action ──────────────

    @pytest.mark.asyncio
    async def test_async_guard_action_advisory_yields_check_result(self) -> None:
        async with _make_async_client(_ok_handler({"outcome": "ALLOW"})) as client:
            async with client.guard_action(
                actor_id="x", action_type="READ", resource_type="x",
                jurisdiction="x", domains=["x"],
            ) as result:
                assert result.outcome == "ALLOW"

    @pytest.mark.asyncio
    async def test_async_guard_action_block_raises_before_yield(self) -> None:
        async with _make_async_client(_ok_handler({"outcome": "BLOCK"})) as client:
            with pytest.raises(BlockedError):
                async with client.guard_action(
                    actor_id="x", action_type="WRITE", resource_type="x",
                    jurisdiction="x", domains=["x"],
                ):
                    pass  # body should never run

    @pytest.mark.asyncio
    async def test_async_guard_action_allow_with_args_yields_approved(self) -> None:
        async with _make_async_client(_ok_handler({"outcome": "ALLOW"})) as client:
            async with client.guard_action(
                actor_id="x", action_type="WRITE", resource_type="x",
                jurisdiction="x", domains=["x"],
                args={"k": "v"},
            ) as approved:
                assert approved.outcome == "ALLOW"
                assert dict(approved.args) == {"k": "v"}


# ─── Misc ──────────────────────────────────────────────────────────────────

class TestPackageVersion:
    def test_version_string_present(self) -> None:
        from rhetra import __version__
        assert isinstance(__version__, str)
        assert __version__.startswith("0.1.0a")
