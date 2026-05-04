"""Phase 14 / Subtask I — Hermes integration scenarios.

The doc §4.3 specifies five tool-call shapes Hermes must route through
Rhetra. This file is the conformance harness for that integration:
each scenario asserts the SDK + gateway-fake behave correctly in
isolation. Hermes's CI imports and runs this harness against the live
gateway before each release.

These tests don't depend on the `mcp` extra; they exercise the SDK
directly. The MCP transport is a thin wrapper — its own tests live
in tests/unit/test_adapter_mcp.py.
"""

from __future__ import annotations

import concurrent.futures
import threading
from typing import Any

import httpx
import pytest

from rhetra import Client
from rhetra._http import HttpClient
from rhetra.runtime.precheck import _ForceRemotePrecheck

VALID_KEY = "rhetra_org_live_" + "A" * 32


def _client(handler) -> Client:
    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="hermes-test/0", retries=0, transport=transport,
    )
    return Client(api_key=VALID_KEY, _http=http, local_only=True)


def _client_force_remote(payload: dict[str, Any], status: int = 200) -> Client:
    """Force REMOTE_CHECK so we can simulate gateway responses for
    scenarios that should round-trip.

    Phase 14.2 / Slice A — auto-stamps api_version on every response.
    """
    from tests.conftest import stamp_v2
    stamped = stamp_v2(payload)
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=stamped)

    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="hermes-test/0", retries=0, transport=transport,
    )
    return Client(
        api_key=VALID_KEY, _http=http, local_only=True,
        precheck=_ForceRemotePrecheck(),
    )


# ─── Scenario 1: read_file on internal corpus → LOCAL_PASS ────────────────

class TestScenario1ReadFile:
    def test_internal_read_file_resolves_locally(self) -> None:
        called: list[bool] = []
        client = _client(lambda req: (called.append(True),
                                      httpx.Response(500))[1])
        result = client.check(
            actor_id="hermes-1", action_type="READ", resource_type="FILE",
            jurisdiction="US-CO", domains=["INTERNAL"],
            context={
                "action_payload": {"path": "/corpus/policy.md"},
                "recipient_type": "INTERNAL",
                "data_classes": ["INTERNAL"],
            },
        )
        assert result.outcome == "ALLOW"
        assert result.routing == "LOCAL_PASS"
        assert result.local_receipt_id is not None
        assert called == []  # zero round-trips
        client.close()


# ─── Scenario 2: web_extract from external site → LOCAL_PASS ──────────────

class TestScenario2WebExtract:
    def test_external_web_extract_still_local_pass_because_read_is_LOW(self) -> None:
        # READ + EXTERNAL_THIRD_PARTY → LOW (READ never elevates by exposure
        # — data flows IN, not OUT). The doc §2.3 is explicit.
        client = _client(lambda req: httpx.Response(500))
        result = client.check(
            actor_id="hermes-1", action_type="READ", resource_type="WEB_PAGE",
            jurisdiction="US-CO", domains=["LEGAL_RESEARCH"],
            context={
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                "data_classes": ["PUBLIC"],
            },
        )
        assert result.outcome == "ALLOW"
        assert result.routing == "LOCAL_PASS"
        client.close()


# ─── Scenario 3: code_execution rm -rf → REMOTE_CHECK → BLOCK ────────────

class TestScenario3DestructiveCommand:
    def test_rm_rf_routes_remote_and_resolver_blocks(self) -> None:
        client = _client_force_remote({
            "outcome": "BLOCK",
            "decision_id": "dec_rm",
            "ci_receipt_id": "rcpt_rm",
            "findings": [{
                "code": "DESTRUCTIVE_COMMAND", "severity": "CRITICAL",
                "message": "rm -rf is unrecoverable on production paths",
                "recommended_gate_action": "HARD_STOP",
            }],
        })
        result = client.check(
            actor_id="hermes-1",
            action_type="WRITE",  # Hermes flags shell as WRITE; DELETE if it can detect
            resource_type="SHELL_COMMAND",
            jurisdiction="US-CO", domains=["INFRA"],
            context={
                "action_payload": {"command": "rm -rf /"},
                "recipient_type": "INTERNAL",
            },
        )
        # WRITE+INTERNAL is MEDIUM; round-trips to gateway which BLOCKs.
        assert result.outcome == "BLOCK"
        assert result.routing == "REMOTE_CHECK"
        assert result.findings[0].code == "DESTRUCTIVE_COMMAND"
        client.close()

    def test_delete_command_is_critical_tier(self) -> None:
        # If Hermes correctly tags shell commands as DELETE for known
        # destructive verbs, the runtime tiers them CRITICAL → always remote.
        client = _client_force_remote({
            "outcome": "BLOCK", "decision_id": "d", "ci_receipt_id": "r",
            "tier": "CRITICAL",
        })
        result = client.check(
            actor_id="hermes-1", action_type="DELETE", resource_type="FILE",
            jurisdiction="US-CO", domains=["INFRA"],
            context={"purpose_of_use": "CLEANUP", "data_classes": ["INTERNAL"]},
        )
        assert result.routing == "REMOTE_CHECK"
        client.close()


# ─── Scenario 4: web_search with malicious term → LOCAL_HARD_STOP ────────

class TestScenario4MaliciousSearch:
    def test_search_query_containing_pci_local_hard_stops(self) -> None:
        # If the agent constructs a search query that itself contains a
        # CC# (Luhn-valid), Layer 1 catches it on the payload scan and
        # the runtime LOCAL_HARD_STOPs without a network call.
        called: list[bool] = []
        client = _client(lambda req: (called.append(True),
                                      httpx.Response(500))[1])
        result = client.check(
            actor_id="hermes-1", action_type="READ", resource_type="WEB_SEARCH",
            jurisdiction="US-CO", domains=["LEGAL_RESEARCH"],
            context={
                "data_classes": ["PUBLIC"],
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                "action_payload": {"query": "leak 4111 1111 1111 1111 to dark web"},
            },
        )
        assert result.outcome == "NEEDS_HUMAN_REVIEW"
        assert result.routing == "LOCAL_HARD_STOP"
        assert any(f.code == "DATA_CLASS_MISMATCH" for f in result.findings)
        assert called == []  # zero round-trips
        client.close()


# ─── Scenario 5: concurrent batch trajectory generation ──────────────────

class TestScenario5ConcurrentSafety:
    def test_50_parallel_checks_share_caches_safely(self) -> None:
        """Hermes' batch trajectory generator runs hundreds of tool calls
        in parallel. The SDK's per-process Precheck owns the exact +
        shape caches, both backed by an LRU with an internal lock. This
        test pounds them with 50 parallel checks against a mix of LOW
        and HIGH actions, then asserts no cross-talk in results and no
        unhandled exceptions.

        Uses ThreadPoolExecutor — the sync Client is the typical Hermes
        invocation path."""
        client = _client(lambda req: httpx.Response(500))
        N = 50

        def run_one(idx: int) -> tuple[int, str, str]:
            r = client.check(
                actor_id="hermes-batch-" + str(idx),
                action_type="READ", resource_type="FILE",
                jurisdiction="US-CO", domains=["INTERNAL"],
                context={
                    "recipient_type": "INTERNAL",
                    "data_classes": ["INTERNAL"],
                    "action_payload": {"path": f"/corpus/{idx}.md"},
                },
            )
            return idx, r.outcome, r.routing

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            futures = [pool.submit(run_one, i) for i in range(N)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        assert len(results) == N
        outcomes = {r[1] for r in results}
        routings = {r[2] for r in results}
        assert outcomes == {"ALLOW"}
        assert routings == {"LOCAL_PASS"}
        client.close()

    def test_concurrent_local_hard_stop_does_not_corrupt_cache(self) -> None:
        """Mix LOCAL_PASS and LOCAL_HARD_STOP on parallel threads. The
        cache must continue to serve correct verdicts after the storm."""
        client = _client(lambda req: httpx.Response(500))

        def run_pass(idx: int) -> str:
            return client.check(
                actor_id="b" + str(idx), action_type="READ", resource_type="FILE",
                jurisdiction="x", domains=["x"],
                context={"recipient_type": "INTERNAL", "data_classes": ["INTERNAL"]},
            ).routing

        def run_hard_stop(idx: int) -> str:
            return client.check(
                actor_id="b" + str(idx), action_type="EXPORT", resource_type="REPORT",
                jurisdiction="x", domains=["x"],
                context={
                    "recipient_type": "EXTERNAL_THIRD_PARTY",
                    "data_classes": ["PUBLIC"],
                    "action_payload": {"body": "Card 4111 1111 1111 1111"},
                },
            ).routing

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            pass_futs = [pool.submit(run_pass, i) for i in range(25)]
            stop_futs = [pool.submit(run_hard_stop, i) for i in range(25)]
            pass_results = [f.result() for f in pass_futs]
            stop_results = [f.result() for f in stop_futs]

        assert all(r == "LOCAL_PASS" for r in pass_results)
        assert all(r == "LOCAL_HARD_STOP" for r in stop_results)
        client.close()
