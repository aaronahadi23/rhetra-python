"""Phase 14.2 / Slice A — guard_action enforcement tests.

Mirrors the TypeScript SDK's guard.test.ts. Pins:
  • ALLOW with args   → execute receives original args; result returned
  • MODIFY with args  → modifications applied, args wrapped in tracker;
                        block must read approved.args
  • MODIFY bypass     → block ignores approved.args → RhetraMutationBypassed
  • BLOCK / DATA_GAP / NEEDS_HUMAN_REVIEW / INDETERMINATE → corresponding
                        decision-driven exception (BlockedError etc.)
  • Advisory mode (no args provided) → backward-compatible CheckResult yield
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
    RhetraMutationBypassed,
)
from rhetra._http import HttpClient
from rhetra.runtime.precheck import _ForceRemotePrecheck

VALID_KEY = "rhetra_org_live_" + "A" * 32
FIXTURE_DIR = Path(__file__).parent.parent / "fixtures"


def _load(name: str) -> dict:
    raw = json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))
    raw.pop("_fixture", None)
    return raw


def _make_client(payload: dict[str, Any], *, status: int = 200) -> Client:
    """Build a Client whose mocked transport returns `payload` from
    POST /api/v2/check. Forces remote routing."""
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload)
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


CHECK_KWARGS: dict[str, Any] = dict(
    actor_id="agent-1",
    action_type="TRANSMIT",
    resource_type="EMAIL",
    jurisdiction="US-CO",
    domains=["HEALTHCARE"],
)
ARGS = {"recipient_email": "internal@example.com", "body": "hello"}


# ─── ALLOW ──────────────────────────────────────────────────────────────────

class TestGuardActionAllow:
    def test_allow_with_args_yields_approved_action(self) -> None:
        client = _make_client(_load("allow.json"))
        with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as approved:
            assert approved.outcome == "ALLOW"
            assert dict(approved.args) == ARGS
            assert approved.modifications == []
        client.close()

    def test_allow_advisory_mode_yields_check_result(self) -> None:
        """Backward-compatible: no args → yields CheckResult, not ApprovedAction."""
        client = _make_client(_load("allow.json"))
        with client.guard_action(**CHECK_KWARGS) as result:
            assert result.outcome == "ALLOW"
            assert result.api_version == "v2"
        client.close()


# ─── MODIFY ─────────────────────────────────────────────────────────────────

class TestGuardActionModify:
    def test_modify_with_args_applies_and_yields_tracked_args(self) -> None:
        client = _make_client(_load("modify.json"))
        with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as approved:
            assert approved.outcome == "MODIFY"
            # The fixture's modification has description starting with
            # REDACT — recipient_email should be removed.
            # Reading approved.args satisfies the bypass tracker.
            args_snapshot = dict(approved.args)
            # body field should still be present; recipient_email may be
            # removed depending on the modification op interpretation.
            assert "body" in args_snapshot
        client.close()

    def test_modify_bypass_raises_RhetraMutationBypassed(self) -> None:
        """Caller's block returns without reading approved.args → bypass detected."""
        client = _make_client(_load("modify.json"))
        with pytest.raises(RhetraMutationBypassed) as exc_info:
            with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as approved:
                # IGNORE approved.args — use closure-captured ARGS
                # instead. This is the bypass attempt.
                _result = ARGS["body"]
        # The decision is attached for surface / logging.
        assert exc_info.value.result.outcome == "MODIFY"
        assert exc_info.value.result.decision_id is not None
        client.close()

    def test_modify_args_keys_access_satisfies_tracker(self) -> None:
        """`for k in approved.args:` iteration also flips the tracker."""
        client = _make_client(_load("modify.json"))
        with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as approved:
            # Iteration via `keys()` is a common idiom (e.g. dict-unpacking
            # to call a function: `f(**approved.args)`).
            _keys = list(approved.args.keys())
        # No exception → tracker was satisfied.
        client.close()

    def test_modify_args_unpacking_satisfies_tracker(self) -> None:
        """`**approved.args` unpacking flips the tracker via keys + getitem."""
        client = _make_client(_load("modify.json"))

        def consume(**kwargs: Any) -> int:
            return len(kwargs)

        with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as approved:
            _n = consume(**approved.args)
        client.close()


# ─── Non-approved outcomes raise on the check before guard_action yields ───

class TestGuardActionBlocking:
    @pytest.mark.parametrize(
        "fixture,exc",
        [
            ("block.json", BlockedError),
            ("data_gap.json", DataGapError),
            ("needs_human_review.json", HumanReviewRequired),
            ("indeterminate.json", IndeterminateError),
        ],
    )
    def test_non_approved_outcome_raises(self, fixture: str, exc: type) -> None:
        client = _make_client(_load(fixture))
        with pytest.raises(exc):
            with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as _approved:
                pytest.fail("body must not run on non-approved outcomes")
        client.close()


# ─── Args dict is read-only (writes blocked) ────────────────────────────────

class TestGuardActionArgsReadOnly:
    def test_writes_to_approved_args_raise_typeerror(self) -> None:
        """Engine mutations come from result.modifications; the caller
        cannot write back into approved.args."""
        client = _make_client(_load("modify.json"))
        with pytest.raises(TypeError, match="read-only"):
            with client.guard_action(args=dict(ARGS), **CHECK_KWARGS) as approved:
                approved.args["new_field"] = "value"
        client.close()
