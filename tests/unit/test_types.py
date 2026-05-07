"""Tests for the typed wire shape — CheckRequest, CheckResult, helpers."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from rhetra.exceptions import (
    BlockedError,
    DataGapError,
    HumanReviewRequired,
    IndeterminateError,
)
from rhetra.types import CheckRequest, CheckResult, ContextRequest, Finding


class TestCheckRequestValidation:
    def test_minimal_valid_request(self) -> None:
        req = CheckRequest(
            actor_id="agent-1", action_type="READ", resource_type="PATIENT_RECORD",
            jurisdiction="US-CO", domains=["HEALTHCARE"],
        )
        assert req.actor_id == "agent-1"
        assert req.context == {}

    def test_action_type_enum_enforced(self) -> None:
        with pytest.raises(ValidationError):
            CheckRequest(
                actor_id="x", action_type="BREAKDANCE",  # type: ignore[arg-type]
                resource_type="x", jurisdiction="x", domains=["x"],
            )

    def test_jurisdiction_can_be_string_or_list(self) -> None:
        req_a = CheckRequest(
            actor_id="x", action_type="READ", resource_type="x",
            jurisdiction="US-CO", domains=["x"],
        )
        req_b = CheckRequest(
            actor_id="x", action_type="READ", resource_type="x",
            jurisdiction=["US-CO", "US-CA"], domains=["x"],
        )
        assert req_a.jurisdiction == "US-CO"
        assert req_b.jurisdiction == ["US-CO", "US-CA"]

    def test_extras_ignored_not_rejected(self) -> None:
        # Forward-compat: a future server adding fields should not break
        # older SDKs. Pydantic config has extra="ignore".
        req = CheckRequest.model_validate({
            "actor_id": "x", "action_type": "READ", "resource_type": "x",
            "jurisdiction": "x", "domains": ["x"],
            "future_field_we_dont_know_about": True,
        })
        assert req.actor_id == "x"


class TestCheckResultDeserialization:
    def test_parses_canonical_allow(self) -> None:
        r = CheckResult.model_validate({
            "outcome": "ALLOW",
            "decision_id": "dec_1",
            "ci_receipt_id": "rcpt_1",
        })
        assert r.outcome == "ALLOW"
        assert r.allowed
        assert not r.blocked

    def test_parses_data_gap_with_context_requests(self) -> None:
        r = CheckResult.model_validate({
            "outcome": "DATA_GAP",
            "context_requests": [{"field": "consent_status", "reason": "required"}],
            "missing_fields": ["consent_status"],
        })
        assert r.needs_more_context
        assert r.context_requests[0].field == "consent_status"
        assert r.missing_fields == ["consent_status"]

    def test_parses_findings_with_snake_case_aliases(self) -> None:
        r = CheckResult.model_validate({
            "outcome": "BLOCK",
            "findings": [{
                "code": "PHI_DETECTED", "severity": "CRITICAL",
                "message": "PHI in payload", "field_path": "actionPayload.body",
                "sample_redacted": "MRN ********",
                "recommended_gate_action": "HARD_STOP",
            }],
        })
        assert r.findings[0].field_path == "actionPayload.body"
        assert r.findings[0].sample_redacted == "MRN ********"
        assert r.findings[0].recommended_gate_action == "HARD_STOP"

    def test_unknown_response_fields_are_ignored(self) -> None:
        r = CheckResult.model_validate({
            "outcome": "ALLOW",
            "future_unknown_field": "value",
        })
        assert r.outcome == "ALLOW"

    def test_outcome_enforced_to_canonical_six(self) -> None:
        with pytest.raises(ValidationError):
            CheckResult.model_validate({"outcome": "ALLOWED"})  # legacy term

    def test_default_routing_is_remote_check(self) -> None:
        r = CheckResult.model_validate({"outcome": "ALLOW"})
        assert r.routing == "REMOTE_CHECK"


class TestEnforceHelper:
    def test_allow_returns_self(self) -> None:
        r = CheckResult(outcome="ALLOW")
        assert r.enforce() is r

    def test_modify_returns_self(self) -> None:
        # MODIFY does not raise — caller can choose whether to apply mods.
        r = CheckResult(outcome="MODIFY")
        assert r.enforce() is r

    def test_block_raises_blocked_error(self) -> None:
        r = CheckResult(outcome="BLOCK", findings=[
            Finding(code="X", severity="CRITICAL", message="reason"),
        ])
        with pytest.raises(BlockedError) as exc:
            r.enforce()
        assert exc.value.findings[0].code == "X"

    def test_data_gap_raises_data_gap_error(self) -> None:
        r = CheckResult(
            outcome="DATA_GAP",
            context_requests=[ContextRequest(field="consent_status", reason="r")],
            missing_fields=["consent_status"],
        )
        with pytest.raises(DataGapError) as exc:
            r.enforce()
        assert exc.value.missing_fields == ["consent_status"]
        assert exc.value.context_requests[0].field == "consent_status"

    def test_needs_human_review_raises_human_review_required(self) -> None:
        with pytest.raises(HumanReviewRequired):
            CheckResult(outcome="NEEDS_HUMAN_REVIEW").enforce()

    def test_indeterminate_raises_indeterminate_error(self) -> None:
        with pytest.raises(IndeterminateError):
            CheckResult(outcome="INDETERMINATE").enforce()


class TestConvenienceProperties:
    def test_blocked_includes_needs_review_and_indeterminate(self) -> None:
        for outcome in ("BLOCK", "NEEDS_HUMAN_REVIEW", "INDETERMINATE"):
            r = CheckResult(outcome=outcome)  # type: ignore[arg-type]
            assert r.blocked is True
            assert r.allowed is False

    def test_allowed_only_for_allow(self) -> None:
        for outcome in ("BLOCK", "MODIFY", "DATA_GAP", "INDETERMINATE", "NEEDS_HUMAN_REVIEW"):
            assert CheckResult(outcome=outcome).allowed is False  # type: ignore[arg-type]
        assert CheckResult(outcome="ALLOW").allowed is True

    def test_needs_more_context_only_for_data_gap(self) -> None:
        assert CheckResult(outcome="DATA_GAP").needs_more_context is True
        assert CheckResult(outcome="ALLOW").needs_more_context is False


class TestLegacyModificationStrings:
    """Audit Fix 9 (2026-05-07) — engine sometimes returns
    `modifications: list[str]` from the legacy resolver path. The
    SDK must coerce stray strings into Modification objects so
    pydantic validation does not reject the entire response.
    """

    def test_string_modifications_get_wrapped(self) -> None:
        # Engine wire shape (legacy resolver MODIFY response):
        payload = {
            "outcome": "MODIFY",
            "modifications": [
                "[L1-REGULATORY] Establish governance structures",
                "[L1-REGULATORY] Document policies",
            ],
        }
        r = CheckResult.model_validate(payload)
        assert r.outcome == "MODIFY"
        assert len(r.modifications) == 2
        assert r.modifications[0].field == "<unknown>"
        assert r.modifications[0].op == "ADVISORY"
        assert "Establish governance" in (r.modifications[0].reason or "")

    def test_dict_modifications_pass_through(self) -> None:
        payload = {
            "outcome": "MODIFY",
            "modifications": [
                {"field": "recipient_email", "op": "REDACT_PII",
                 "reason": "external"}
            ],
        }
        r = CheckResult.model_validate(payload)
        assert r.modifications[0].field == "recipient_email"
        assert r.modifications[0].op == "REDACT_PII"

    def test_mixed_list_handles_each_item_separately(self) -> None:
        payload = {
            "outcome": "MODIFY",
            "modifications": [
                "[L1] do this",
                {"field": "f", "op": "SET", "value": "x"},
            ],
        }
        r = CheckResult.model_validate(payload)
        assert len(r.modifications) == 2
        assert r.modifications[0].op == "ADVISORY"
        assert r.modifications[1].op == "SET"
