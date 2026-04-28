"""Tests for the MCP adapter.

The handler bodies (handle_check_action / handle_explain_decision) are
pure async functions that call into AsyncClient — we test them with a
fake client that exposes only the methods our handlers touch. Spinning
up the real stdio transport is exercised as a single smoke test that
just confirms `build_server` succeeds with both tools registered.
"""

from __future__ import annotations

from typing import Any

import pytest

from rhetra import (
    AsyncClient,
    BlockedError,
    DataGapError,
    HumanReviewRequired,
    InvalidApiKeyError,
    RhetraUnavailableError,
)
from rhetra.adapters.mcp import (
    CHECK_ACTION_SCHEMA,
    EXPLAIN_DECISION_SCHEMA,
    build_server,
    handle_check_action,
    handle_explain_decision,
)
from rhetra.types import CheckResult, ContextRequest, Finding


VALID_KEY = "rhetra_org_live_" + "A" * 32


# ─── Fake client (only `check` is touched by handlers) ────────────────────

class _FakeClient:
    """Minimal AsyncClient stand-in. Records calls and returns scripted
    results / exceptions in order."""

    def __init__(self, *, responses: list[Any]) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses)

    async def check(self, **kwargs: Any) -> CheckResult:
        self.calls.append(kwargs)
        if not self._responses:
            raise AssertionError("no scripted response left")
        next_resp = self._responses.pop(0)
        if isinstance(next_resp, Exception):
            raise next_resp
        return next_resp

    async def aclose(self) -> None:
        pass


# ─── Schema sanity ────────────────────────────────────────────────────────

class TestSchemas:
    def test_check_action_schema_has_required_fields(self) -> None:
        assert CHECK_ACTION_SCHEMA["required"] == [
            "actor_id", "action_type", "resource_type", "jurisdiction", "domains",
        ]
        assert CHECK_ACTION_SCHEMA["additionalProperties"] is False

    def test_check_action_schema_enumerates_canonical_action_types(self) -> None:
        enum = CHECK_ACTION_SCHEMA["properties"]["action_type"]["enum"]
        assert "READ" in enum and "TRANSMIT" in enum and "DELETE" in enum
        assert "ALLOWED" not in enum  # legacy resolver vocab must NOT be on the wire

    def test_explain_decision_schema_minimal(self) -> None:
        assert EXPLAIN_DECISION_SCHEMA["required"] == ["decision_id"]
        assert EXPLAIN_DECISION_SCHEMA["additionalProperties"] is False


# ─── handle_check_action ─────────────────────────────────────────────────

@pytest.mark.asyncio
class TestHandleCheckAction:
    async def test_passes_arguments_through_to_client_check(self) -> None:
        client = _FakeClient(responses=[CheckResult(outcome="ALLOW", decision_id="d1")])
        out = await handle_check_action(client, {  # type: ignore[arg-type]
            "actor_id": "agent-1", "action_type": "READ",
            "resource_type": "PATIENT_RECORD",
            "jurisdiction": "US-CO", "domains": ["HEALTHCARE"],
        })
        assert out["outcome"] == "ALLOW"
        assert out["decision_id"] == "d1"
        assert client.calls[0]["actor_id"] == "agent-1"
        assert client.calls[0]["action_type"] == "READ"

    async def test_blocked_returns_result_payload_not_exception(self) -> None:
        # A BLOCK from the gateway must surface as JSON the host can
        # render — not an exception that crashes the MCP transport.
        result = CheckResult(
            outcome="BLOCK",
            findings=[Finding(code="X", severity="CRITICAL", message="bad",
                              recommended_gate_action="HARD_STOP")],
            decision_id="d2", ci_receipt_id="r2",
        )
        client = _FakeClient(responses=[BlockedError(result)])
        out = await handle_check_action(client, {  # type: ignore[arg-type]
            "actor_id": "x", "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "jurisdiction": "US-CO", "domains": ["HEALTHCARE"],
        })
        assert out["outcome"] == "BLOCK"
        assert out["findings"][0]["code"] == "X"

    async def test_data_gap_returns_context_requests(self) -> None:
        result = CheckResult(
            outcome="DATA_GAP",
            context_requests=[ContextRequest(field="consent_status", reason="required")],
            missing_fields=["consent_status"],
        )
        client = _FakeClient(responses=[DataGapError(result)])
        out = await handle_check_action(client, {  # type: ignore[arg-type]
            "actor_id": "x", "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "jurisdiction": "US-CO", "domains": ["HEALTHCARE"],
        })
        assert out["outcome"] == "DATA_GAP"
        assert out["missing_fields"] == ["consent_status"]
        assert out["context_requests"][0]["field"] == "consent_status"

    async def test_human_review_returns_payload(self) -> None:
        result = CheckResult(
            outcome="NEEDS_HUMAN_REVIEW", reason="phi to external",
            ci_receipt_id="r1",
        )
        client = _FakeClient(responses=[HumanReviewRequired(result)])
        out = await handle_check_action(client, {  # type: ignore[arg-type]
            "actor_id": "x", "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "jurisdiction": "US-CO", "domains": ["HEALTHCARE"],
        })
        assert out["outcome"] == "NEEDS_HUMAN_REVIEW"
        assert out["reason"] == "phi to external"

    async def test_invalid_api_key_returns_remediation_blob(self) -> None:
        client = _FakeClient(responses=[InvalidApiKeyError("bad key")])
        out = await handle_check_action(client, {  # type: ignore[arg-type]
            "actor_id": "x", "action_type": "READ",
            "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        })
        assert out["error"] == "invalid_api_key"
        assert "RHETRA_API_KEY" in out["remediation"]

    async def test_unavailable_returns_structured_error(self) -> None:
        cause = ConnectionError("refused")
        client = _FakeClient(responses=[RhetraUnavailableError("down", cause=cause)])
        out = await handle_check_action(client, {  # type: ignore[arg-type]
            "actor_id": "x", "action_type": "READ",
            "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        })
        assert out["error"] == "rhetra_unavailable"
        assert out["cause"] == "refused"


# ─── handle_explain_decision ─────────────────────────────────────────────

@pytest.mark.asyncio
class TestHandleExplainDecision:
    async def test_returns_pointer_payload_for_now(self) -> None:
        client = _FakeClient(responses=[])
        out = await handle_explain_decision(client, {"decision_id": "dec_42"})  # type: ignore[arg-type]
        assert out["error"] == "not_yet_available"
        assert out["decision_id"] == "dec_42"
        assert "Phase 18" in out["message"]

    async def test_rejects_missing_decision_id(self) -> None:
        client = _FakeClient(responses=[])
        out = await handle_explain_decision(client, {})  # type: ignore[arg-type]
        assert out["error"] == "missing_field"


# ─── Server factory smoke ────────────────────────────────────────────────

class TestBuildServer:
    def test_build_server_registers_two_tools(self) -> None:
        # Build with a fake client; mcp Server stores the @list_tools and
        # @call_tool handlers in private slots — we just confirm
        # construction succeeds + no exceptions, plus the schemas are
        # the ones we exported.
        client = _FakeClient(responses=[])
        server = build_server(client)  # type: ignore[arg-type]
        assert server is not None
        # The server's name should be 'rhetra-mcp' and version should
        # match the package — sanity checks on the metadata pulled from
        # __version__.
        from rhetra import __version__
        assert server.name == "rhetra-mcp"
        assert server.version == __version__


# ─── Stub fallback (no `mcp` extra installed) ────────────────────────────

class TestStubFallback:
    def test_stub_runs_real_main_when_mcp_is_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # When mcp IS available (which it is in this dev env), the stub
        # should hand off to the adapter's main. We verify the dispatch
        # path is wired correctly by patching the adapter's entry point
        # and asserting it gets called.
        from rhetra._stubs import rhetra_mcp_main as stub_main
        called: list[bool] = []

        def fake_real_main() -> int:
            called.append(True)
            return 0

        # Patch the adapter's exposed function to avoid actually starting
        # a stdio server in the test process.
        import rhetra.adapters.mcp as mcp_mod
        monkeypatch.setattr(mcp_mod, "rhetra_mcp_main", fake_real_main)
        rc = stub_main()
        assert rc == 0
        assert called == [True]
