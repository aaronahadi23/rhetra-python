"""Phase 14.2 / Slice B / Subtask B5 — LangChain wrapper tests.

Pins the doctrine the doc demands of B5:

  • Wrap-not-callback: enforcement happens in the wrapped tool's
    ``_run`` body. A BLOCK fixture proves the original tool is never
    called; only the wrapper sees the request.
  • ALLOW passes args through unmodified.
  • MODIFY applies the engine's modifications and the wrapper's
    own ``approved.args`` access satisfies the bypass tracker.
  • The four non-approved outcomes (BLOCK / DATA_GAP /
    NEEDS_HUMAN_REVIEW / INDETERMINATE) all raise their typed
    ``RhetraError`` subclass before the original tool runs.
  • RhetraTool() direct instantiation is rejected — the class is a
    factory namespace, not a constructible type.
  • RhetraCallbackHandler is observability-only: its callback methods
    return ``None`` and never decide whether to re-raise.

LangChain is optional. We skip the entire file if ``langchain_core``
is not installed; the wrapper module still imports cleanly because
its langchain_core import is deferred to ``RhetraTool.wrap``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from rhetra import (
    BlockedError,
    Client,
    DataGapError,
    HumanReviewRequired,
    IndeterminateError,
)
from rhetra._http import HttpClient
from rhetra.runtime.precheck import _ForceRemotePrecheck

langchain_core = pytest.importorskip("langchain_core")
from langchain_core.tools import tool  # noqa: E402

from rhetra.integrations.langchain import (  # noqa: E402
    RhetraCallbackHandler,
    RhetraTool,
)

VALID_KEY = "rhetra_org_live_" + "A" * 32
FIXTURE_DIR = Path(__file__).parent.parent / "fixtures"


def _load(name: str) -> dict[str, Any]:
    raw = json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))
    raw.pop("_fixture", None)
    return raw


def _make_client(payload: dict[str, Any]) -> Client:
    def handler(req: httpx.Request) -> httpx.Response:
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


def _make_capturing_tool(captured: list[dict[str, Any]]):
    """Build a LangChain tool that records every kwargs dict it
    receives. Lets us assert exactly what the wrapper passed through
    on ALLOW vs MODIFY."""
    @tool
    def echo_tool(message: str) -> str:
        """Echo the input message."""
        captured.append({"message": message})
        return f"echoed: {message}"
    return echo_tool


WRAP_KWARGS: dict[str, Any] = dict(
    actor_id="agent-1",
    domains=["HEALTHCARE"],
    jurisdiction="US-CO",
    action_type="WRITE",
)


# ─── Factory contract ───────────────────────────────────────────────────────

class TestRhetraToolFactory:
    def test_direct_instantiation_raises_typeerror(self) -> None:
        with pytest.raises(TypeError, match="factory namespace"):
            RhetraTool()

    def test_wrap_returns_basetool_instance(self) -> None:
        from langchain_core.tools import BaseTool
        client = _make_client(_load("allow.json"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        assert isinstance(guarded, BaseTool)
        client.close()

    def test_wrap_preserves_name_and_description(self) -> None:
        client = _make_client(_load("allow.json"))
        captured: list[dict[str, Any]] = []
        original = _make_capturing_tool(captured)
        guarded = RhetraTool.wrap(original, client=client, **WRAP_KWARGS)
        assert guarded.name == original.name == "echo_tool"
        # Description should mirror so the agent harness sees the
        # original prompt copy.
        assert guarded.description == original.description
        client.close()

    def test_wrap_uses_distinct_class_name_for_traceback(self) -> None:
        client = _make_client(_load("allow.json"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        assert type(guarded).__name__ == "Guarded_echo_tool"
        client.close()


# ─── ALLOW — happy path ─────────────────────────────────────────────────────

class TestAllow:
    def test_allow_invokes_original_with_original_args(self) -> None:
        client = _make_client(_load("allow.json"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        result = guarded.invoke({"message": "hello world"})
        assert result == "echoed: hello world"
        assert captured == [{"message": "hello world"}]
        client.close()


# ─── BLOCK — hard stop, original tool never runs ───────────────────────────

class TestBlock:
    def test_block_raises_and_original_never_runs(self) -> None:
        client = _make_client(_load("block.json"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        with pytest.raises(BlockedError):
            guarded.invoke({"message": "hello"})
        # The whole point of wrap-not-callback: the body never ran.
        assert captured == []
        client.close()

    @pytest.mark.parametrize(
        "fixture,exc",
        [
            ("data_gap.json", DataGapError),
            ("needs_human_review.json", HumanReviewRequired),
            ("indeterminate.json", IndeterminateError),
        ],
    )
    def test_other_non_approved_outcomes_also_block_the_body(
        self, fixture: str, exc: type,
    ) -> None:
        client = _make_client(_load(fixture))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        with pytest.raises(exc):
            guarded.invoke({"message": "hello"})
        assert captured == []
        client.close()


# ─── MODIFY — engine's mutation is applied before invoke ───────────────────

class TestModify:
    """The fixture's modification removes ``recipient_email`` (REDACT_PII).
    We swap in a custom modification fixture that targets ``message``
    with a SET op so the result is observable on the captured tool."""

    def _modify_message_to(self, replacement: str) -> dict[str, Any]:
        base = _load("modify.json")
        base["modifications"] = [{
            "field": "message",
            "op": "SET",
            "value": replacement,
            "reason": "PII redacted",
        }]
        return base

    def test_modify_applies_engine_modification_before_invoke(self) -> None:
        client = _make_client(self._modify_message_to("[REDACTED]"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        result = guarded.invoke({"message": "secret payload"})
        # Original tool received the REPLACED value, not "secret payload".
        assert captured == [{"message": "[REDACTED]"}]
        assert result == "echoed: [REDACTED]"
        client.close()

    def test_modify_satisfies_bypass_tracker(self) -> None:
        """The wrapper itself reads ``dict(approved.args)`` before
        invoking, so no RhetraMutationBypassed should leak out — even
        though the caller (an agent) isn't aware of the tracker
        contract at all."""
        client = _make_client(self._modify_message_to("ok"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        # Should NOT raise RhetraMutationBypassed.
        guarded.invoke({"message": "anything"})
        client.close()


# ─── Async path — _arun routes through guard_action too ────────────────────

class TestAsync:
    @pytest.mark.asyncio
    async def test_arun_allow_invokes_original(self) -> None:
        client = _make_client(_load("allow.json"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        result = await guarded.ainvoke({"message": "async-hi"})
        assert result == "echoed: async-hi"
        assert captured == [{"message": "async-hi"}]
        client.close()

    @pytest.mark.asyncio
    async def test_arun_block_raises_before_original_runs(self) -> None:
        client = _make_client(_load("block.json"))
        captured: list[dict[str, Any]] = []
        guarded = RhetraTool.wrap(
            _make_capturing_tool(captured), client=client, **WRAP_KWARGS,
        )
        with pytest.raises(BlockedError):
            await guarded.ainvoke({"message": "anything"})
        assert captured == []
        client.close()


# ─── _coerce_invocation_args — internal helper ─────────────────────────────

class TestCoerceInvocationArgs:
    """We don't expect agent harnesses to hit these branches in v1, but
    pin them so the helper stays predictable when LangChain shifts how
    it invokes the inner ``_run``."""

    def test_kwargs_path(self) -> None:
        from rhetra.integrations.langchain import _coerce_invocation_args
        out = _coerce_invocation_args((), {"a": 1, "b": 2})
        assert out == {"a": 1, "b": 2}

    def test_single_dict_positional(self) -> None:
        from rhetra.integrations.langchain import _coerce_invocation_args
        out = _coerce_invocation_args(({"a": 1},), {})
        assert out == {"a": 1}

    def test_empty(self) -> None:
        from rhetra.integrations.langchain import _coerce_invocation_args
        out = _coerce_invocation_args((), {})
        assert out == {}

    def test_multi_positional_falls_back_to_numeric_keys(self) -> None:
        from rhetra.integrations.langchain import _coerce_invocation_args
        out = _coerce_invocation_args((1, 2, "x"), {})
        assert out == {"arg_0": 1, "arg_1": 2, "arg_2": "x"}


# ─── RhetraCallbackHandler — observability ONLY, no enforcement ────────────

class TestCallbackHandler:
    """The doc is explicit: callbacks are observers in LangChain's
    design. Pinning each method as a no-op forces a maintainer who
    is tempted to bolt enforcement onto the callback to see this
    test fail and recall the doctrine."""

    def test_construct_with_client(self) -> None:
        client = _make_client(_load("allow.json"))
        handler = RhetraCallbackHandler(client=client)
        assert handler is not None
        client.close()

    def test_on_tool_start_returns_none(self) -> None:
        client = _make_client(_load("allow.json"))
        handler = RhetraCallbackHandler(client=client)
        out = handler.on_tool_start(
            serialized={"name": "x"}, input_str="hi",
        )
        assert out is None
        client.close()

    def test_on_tool_end_returns_none(self) -> None:
        client = _make_client(_load("allow.json"))
        handler = RhetraCallbackHandler(client=client)
        assert handler.on_tool_end(output="result") is None
        client.close()

    def test_on_tool_error_with_rhetra_error_does_not_swallow(self) -> None:
        # Whatever the handler decides about the error, it MUST NOT
        # change the wrapper's already-decided behavior. The handler
        # returns None; it does not re-raise, suppress, or transform.
        from rhetra import CheckResult, RhetraError
        client = _make_client(_load("allow.json"))
        handler = RhetraCallbackHandler(client=client)
        # Synthetic decision so BlockedError accepts the constructor;
        # the handler doesn't introspect it.
        result = CheckResult.model_validate(_load("block.json"))
        err = BlockedError(result)
        assert isinstance(err, RhetraError)
        assert handler.on_tool_error(err) is None
        client.close()

    def test_on_tool_error_with_non_rhetra_error_returns_none(self) -> None:
        client = _make_client(_load("allow.json"))
        handler = RhetraCallbackHandler(client=client)
        assert handler.on_tool_error(ValueError("oops")) is None
        client.close()

    def test_handler_is_not_a_basetool(self) -> None:
        # Document the shape: the handler is NOT a BaseTool. If a
        # future refactor merges them, this test fails and forces a
        # re-read of the wrap-vs-callback distinction.
        from langchain_core.tools import BaseTool
        client = _make_client(_load("allow.json"))
        handler = RhetraCallbackHandler(client=client)
        assert not isinstance(handler, BaseTool)
        client.close()
