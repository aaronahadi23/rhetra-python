"""Tests for the LangGraph adapter.

Includes a real StateGraph integration test: build a workflow with
RhetraGuard + rhetra_router and verify the conditional-edge routing
fires correctly for each canonical outcome. This is the Subtask G
'definition of done' test.
"""

from __future__ import annotations

from typing import Any, TypedDict

import httpx
import pytest

from rhetra import Client, CheckResult, Finding
from rhetra._http import HttpClient
from rhetra.adapters.langgraph import (
    DEFAULT_EDGE_MAP,
    RhetraGuard,
    make_guard_and_router,
    rhetra_router,
)
from rhetra.runtime.precheck import _ForceRemotePrecheck

VALID_KEY = "rhetra_org_live_" + "A" * 32


def _client_returning(payload: dict[str, Any]) -> Client:
    """Build a Client whose mocked transport returns `payload` from
    POST /api/v2/check. Forces remote routing so the LangGraph guard's
    behavior is observable.

    Phase 14.2 / Slice A — auto-stamps api_version on every response.
    """
    from tests.conftest import stamp_v2
    stamped = stamp_v2(payload)
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/v2/check":
            return httpx.Response(200, json=stamped)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    http = HttpClient(
        base_url="https://api.rhetra.io", api_key=VALID_KEY,
        user_agent="t", retries=0, transport=transport,
    )
    return Client(
        api_key=VALID_KEY, _http=http,
        precheck=_ForceRemotePrecheck(),
        local_only=True,
    )


# ─── Default edge map sanity ──────────────────────────────────────────────

class TestDefaultEdgeMap:
    def test_covers_all_canonical_outcomes(self) -> None:
        for o in ("ALLOW", "BLOCK", "MODIFY", "INDETERMINATE", "DATA_GAP", "NEEDS_HUMAN_REVIEW"):
            assert o in DEFAULT_EDGE_MAP

    def test_block_routes_to_block_handler_not_tool(self) -> None:
        assert DEFAULT_EDGE_MAP["BLOCK"] == "block_handler_node"
        assert DEFAULT_EDGE_MAP["BLOCK"] != DEFAULT_EDGE_MAP["ALLOW"]

    def test_indeterminate_routes_to_human_review(self) -> None:
        # Per Phase 14 doc, INDETERMINATE means "the law is genuinely
        # unresolved on this evidence" — that's a human's call.
        assert DEFAULT_EDGE_MAP["INDETERMINATE"] == "human_review_node"


# ─── RhetraGuard (sync) ──────────────────────────────────────────────────

class TestRhetraGuardSync:
    def test_attaches_check_result_under_rhetra_key(self) -> None:
        client = _client_returning({"outcome": "ALLOW", "decision_id": "d1"})
        guard = RhetraGuard(client=client)

        new_state = guard({"rhetra_request": {
            "actor_id": "agent-1", "action_type": "READ",
            "resource_type": "PATIENT_RECORD",
            "jurisdiction": "US-CO", "domains": ["HEALTHCARE"],
        }})
        assert isinstance(new_state["rhetra"], CheckResult)
        assert new_state["rhetra"].outcome == "ALLOW"
        client.close()

    def test_preserves_other_state_fields(self) -> None:
        client = _client_returning({"outcome": "ALLOW"})
        guard = RhetraGuard(client=client)
        new_state = guard({
            "rhetra_request": {
                "actor_id": "x", "action_type": "READ", "resource_type": "x",
                "jurisdiction": "x", "domains": ["x"],
            },
            "previous_step_output": "some prior agent thought",
        })
        assert new_state["previous_step_output"] == "some prior agent thought"
        client.close()

    def test_missing_rhetra_request_raises_clear_keyerror(self) -> None:
        client = _client_returning({"outcome": "ALLOW"})
        guard = RhetraGuard(client=client)
        with pytest.raises(KeyError, match="rhetra_request"):
            guard({})
        client.close()

    def test_block_attaches_findings(self) -> None:
        client = _client_returning({
            "outcome": "BLOCK",
            "findings": [{
                "code": "X", "severity": "CRITICAL", "message": "bad",
                "recommended_gate_action": "HARD_STOP",
            }],
        })
        guard = RhetraGuard(client=client)
        new_state = guard({"rhetra_request": {
            "actor_id": "x", "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "jurisdiction": "x", "domains": ["x"],
        }})
        result: CheckResult = new_state["rhetra"]
        assert result.outcome == "BLOCK"
        assert result.findings[0].code == "X"
        client.close()


# ─── rhetra_router ───────────────────────────────────────────────────────

class TestRhetraRouter:
    def test_routes_each_outcome_to_default_edge(self) -> None:
        for outcome, expected in DEFAULT_EDGE_MAP.items():
            assert rhetra_router({"rhetra": CheckResult(outcome=outcome)}) == expected

    def test_falls_back_when_no_result_in_state(self) -> None:
        assert rhetra_router({}) == "block_handler_node"

    def test_falls_back_for_non_check_result_value(self) -> None:
        # If something else attached a non-CheckResult under "rhetra",
        # don't trust it — return fallback.
        assert rhetra_router({"rhetra": "junk"}) == "block_handler_node"

    def test_custom_edge_map_overrides_defaults(self) -> None:
        custom = {"ALLOW": "go", "BLOCK": "stop"}
        assert rhetra_router(
            {"rhetra": CheckResult(outcome="ALLOW")},
            edge_map=custom, fallback="default",
        ) == "go"
        assert rhetra_router(
            {"rhetra": CheckResult(outcome="MODIFY")},
            edge_map=custom, fallback="default",
        ) == "default"

    def test_custom_state_key(self) -> None:
        assert rhetra_router(
            {"my_rhetra_field": CheckResult(outcome="ALLOW")},
            state_key="my_rhetra_field",
        ) == "tool_node"


# ─── make_guard_and_router ───────────────────────────────────────────────

class TestMakeGuardAndRouter:
    def test_returns_guard_and_router_for_sync_client(self) -> None:
        client = _client_returning({"outcome": "ALLOW"})
        guard, router = make_guard_and_router(client)
        assert isinstance(guard, RhetraGuard)
        # Router is a closure: routing from a state with a CheckResult must work.
        assert router({"rhetra": CheckResult(outcome="ALLOW")}) == "tool_node"
        client.close()


# ─── Real LangGraph workflow integration (Subtask G DoD) ──────────────────

class _State(TypedDict, total=False):
    rhetra_request: dict[str, Any]
    rhetra: CheckResult
    where: str  # which terminal node fired


@pytest.mark.skipif("not __import__('langgraph')")
class TestLangGraphWorkflow:
    """Build a real LangGraph workflow with the adapter and assert
    conditional-edge routing fires correctly for each canonical outcome.

    This is the Subtask G 'done' test:
      ALLOW                → tool_node
      NEEDS_HUMAN_REVIEW   → human_review_node
      BLOCK                → block_handler_node
    """

    def _build_graph(self, client: Client) -> Any:
        from langgraph.graph import END, START, StateGraph

        graph = StateGraph(_State)
        guard = RhetraGuard(client=client)

        def _tool_node(state: _State) -> _State:
            return {**state, "where": "tool"}

        def _block_handler_node(state: _State) -> _State:
            return {**state, "where": "block"}

        def _human_review_node(state: _State) -> _State:
            return {**state, "where": "human_review"}

        def _data_gap_node(state: _State) -> _State:
            return {**state, "where": "data_gap"}

        graph.add_node("rhetra_guard", guard)
        graph.add_node("tool_node", _tool_node)
        graph.add_node("block_handler_node", _block_handler_node)
        graph.add_node("human_review_node", _human_review_node)
        graph.add_node("data_gap_node", _data_gap_node)
        graph.add_edge(START, "rhetra_guard")
        graph.add_conditional_edges(
            "rhetra_guard", rhetra_router,
            {
                "tool_node": "tool_node",
                "block_handler_node": "block_handler_node",
                "human_review_node": "human_review_node",
                "data_gap_node": "data_gap_node",
            },
        )
        for terminal in ("tool_node", "block_handler_node",
                         "human_review_node", "data_gap_node"):
            graph.add_edge(terminal, END)
        return graph.compile()

    def test_allow_routes_to_tool_node(self) -> None:
        client = _client_returning({"outcome": "ALLOW", "decision_id": "d"})
        wf = self._build_graph(client)
        out = wf.invoke({"rhetra_request": {
            "actor_id": "x", "action_type": "READ", "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        }})
        assert out["where"] == "tool"
        client.close()

    def test_block_routes_to_block_handler(self) -> None:
        client = _client_returning({"outcome": "BLOCK"})
        wf = self._build_graph(client)
        out = wf.invoke({"rhetra_request": {
            "actor_id": "x", "action_type": "TRANSMIT", "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        }})
        assert out["where"] == "block"
        client.close()

    def test_needs_human_review_routes_to_human_review(self) -> None:
        client = _client_returning({"outcome": "NEEDS_HUMAN_REVIEW"})
        wf = self._build_graph(client)
        out = wf.invoke({"rhetra_request": {
            "actor_id": "x", "action_type": "TRANSMIT", "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        }})
        assert out["where"] == "human_review"
        client.close()

    def test_data_gap_routes_to_data_gap_node(self) -> None:
        client = _client_returning({"outcome": "DATA_GAP"})
        wf = self._build_graph(client)
        out = wf.invoke({"rhetra_request": {
            "actor_id": "x", "action_type": "TRANSMIT", "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        }})
        assert out["where"] == "data_gap"
        client.close()

    def test_modify_routes_to_tool_node(self) -> None:
        client = _client_returning({"outcome": "MODIFY"})
        wf = self._build_graph(client)
        out = wf.invoke({"rhetra_request": {
            "actor_id": "x", "action_type": "TRANSMIT", "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
        }})
        # MODIFY routes to tool_node (the caller decides whether to apply
        # the modifications before invoking the tool).
        assert out["where"] == "tool"
        client.close()
