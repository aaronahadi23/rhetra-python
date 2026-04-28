"""Tests for the exception hierarchy."""

from __future__ import annotations

import pytest

from rhetra.exceptions import (
    BlockedError,
    DataGapError,
    DurableEvidenceWriteError,
    HumanReviewRequired,
    IndeterminateError,
    InvalidApiKeyError,
    RhetraConfigError,
    RhetraError,
    RhetraUnavailableError,
)
from rhetra.types import CheckResult, ContextRequest, Finding


class TestHierarchy:
    def test_all_inherit_from_rhetra_error(self) -> None:
        assert issubclass(BlockedError, RhetraError)
        assert issubclass(DataGapError, RhetraError)
        assert issubclass(HumanReviewRequired, RhetraError)
        assert issubclass(IndeterminateError, RhetraError)
        assert issubclass(RhetraUnavailableError, RhetraError)
        assert issubclass(InvalidApiKeyError, RhetraError)
        assert issubclass(RhetraConfigError, RhetraError)

    def test_durable_evidence_is_an_unavailable_error(self) -> None:
        assert issubclass(DurableEvidenceWriteError, RhetraUnavailableError)


class TestBlockedError:
    def test_attaches_result_and_findings(self) -> None:
        result = CheckResult(
            outcome="BLOCK",
            findings=[Finding(code="X", severity="CRITICAL", message="bad")],
            decision_id="dec_1", ci_receipt_id="rcpt_1",
        )
        err = BlockedError(result)
        assert err.result is result
        assert err.findings[0].code == "X"
        assert err.decision_id == "dec_1"
        assert err.ci_receipt_id == "rcpt_1"
        assert "bad" in str(err)

    def test_default_message_falls_back_to_outcome_when_no_findings(self) -> None:
        result = CheckResult(outcome="BLOCK")
        err = BlockedError(result)
        assert "BLOCK" in str(err)


class TestDataGapError:
    def test_attaches_context_requests_and_missing_fields(self) -> None:
        result = CheckResult(
            outcome="DATA_GAP",
            context_requests=[ContextRequest(field="consent_status", reason="r")],
            missing_fields=["consent_status"],
        )
        err = DataGapError(result)
        assert err.context_requests[0].field == "consent_status"
        assert err.missing_fields == ["consent_status"]


class TestRhetraUnavailableError:
    def test_carries_cause(self) -> None:
        cause = ConnectionError("refused")
        err = RhetraUnavailableError("gateway down", cause=cause)
        assert err.cause is cause
        assert "gateway down" in str(err)

    def test_durable_evidence_is_a_subclass(self) -> None:
        err = DurableEvidenceWriteError("503", cause=None)
        assert isinstance(err, RhetraUnavailableError)
        assert isinstance(err, RhetraError)


class TestRaiseAndCatch:
    """Sanity: each decision-driven exception is raisable + catchable through
    the base class. Catch-all `except RhetraError` works as documented."""

    def test_can_catch_blocked_via_base_class(self) -> None:
        with pytest.raises(RhetraError):
            raise BlockedError(CheckResult(outcome="BLOCK"))

    def test_can_catch_unavailable_via_base_class(self) -> None:
        with pytest.raises(RhetraError):
            raise RhetraUnavailableError("x")
