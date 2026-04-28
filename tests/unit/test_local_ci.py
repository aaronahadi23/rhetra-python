"""Tests for Layer 1 (regex) and Layer 5 (input consistency)."""

from __future__ import annotations

from rhetra.runtime.local_ci import (
    LOCAL_CI_FINDINGS,
    layer1_data_classification,
    layer5_input_consistency,
)


# ─── Layer 1 — patterns ─────────────────────────────────────────────────────

class TestLayer1Patterns:
    def test_ssn_detected(self) -> None:
        f, observed = layer1_data_classification(
            action_payload={"body": "SSN: 123-45-6789"},
        )
        codes = {x.code for x in f}
        assert "SSN_DETECTED" in codes
        assert "PII" in observed

    def test_email_detected_and_redacted(self) -> None:
        f, _ = layer1_data_classification(action_payload={"body": "ops@example.com"})
        e = next(x for x in f if x.code == "EMAIL_DETECTED")
        # Redacted: keep first char + domain
        assert "***" in (e.sample_redacted or "")

    def test_credit_card_with_valid_luhn(self) -> None:
        # A valid VISA test number — passes Luhn.
        f, observed = layer1_data_classification(
            action_payload={"body": "Card 4111 1111 1111 1111"},
        )
        codes = {x.code for x in f}
        assert "CREDIT_CARD_DETECTED" in codes
        assert "PCI" in observed

    def test_credit_card_failing_luhn_is_rejected(self) -> None:
        f, observed = layer1_data_classification(
            action_payload={"body": "Order 1234 5678 9012 3456"},  # not a card
        )
        codes = {x.code for x in f}
        assert "CREDIT_CARD_DETECTED" not in codes
        assert "PCI" not in observed

    def test_mrn_detected_as_phi(self) -> None:
        f, observed = layer1_data_classification(
            action_payload={"body": "Patient MRN-12345678"},
        )
        codes = {x.code for x in f}
        assert "MRN_DETECTED" in codes
        assert "PHI" in observed

    def test_dob_iso_detected(self) -> None:
        f, observed = layer1_data_classification(
            action_payload={"body": "DOB 1990-01-15"},
        )
        codes = {x.code for x in f}
        assert "DOB_ISO_DETECTED" in codes

    def test_phone_detected(self) -> None:
        f, _ = layer1_data_classification(action_payload={"body": "Call 415-555-1234"})
        codes = {x.code for x in f}
        assert "PHONE_US_DETECTED" in codes

    def test_cpt_only_in_medical_context(self) -> None:
        no_ctx, _ = layer1_data_classification(
            action_payload={"body": "Order 12345 widgets"},
        )
        with_ctx, observed = layer1_data_classification(
            action_payload={"body": "Patient procedure code 12345"},
        )
        # Without medical context: ambiguous, no PHI escalation
        assert not any(f.code == "CPT_DETECTED" for f in no_ctx)
        # With medical context: CPT recognized, PHI observed
        assert any(f.code == "CPT_DETECTED" for f in with_ctx)
        assert "PHI" in observed

    def test_ambiguous_finding_recorded_for_contextual(self) -> None:
        no_ctx, _ = layer1_data_classification(
            action_payload={"body": "Order 12345 widgets"},
        )
        codes = {f.code for f in no_ctx}
        assert "AMBIGUOUS_CPT" in codes

    def test_no_payload_no_findings(self) -> None:
        f, observed = layer1_data_classification(action_payload=None)
        assert f == []
        assert observed == ()

    def test_walks_nested_payload(self) -> None:
        f, observed = layer1_data_classification(
            action_payload={"meta": {"notes": ["SSN 123-45-6789"]}},
        )
        assert any(x.code == "SSN_DETECTED" for x in f)
        # Field path reflects the nested structure
        ssn = next(x for x in f if x.code == "SSN_DETECTED")
        assert ssn.field_path is not None
        assert "notes" in ssn.field_path


class TestLayer1Mismatch:
    def test_claimed_public_observed_phi_triggers_hard_stop_finding(self) -> None:
        f, _ = layer1_data_classification(
            action_payload={"body": "MRN-12345678"},
            claimed_data_classes=("PUBLIC",),
        )
        mismatch = next(x for x in f if x.code == "DATA_CLASS_MISMATCH")
        assert mismatch.recommended_gate_action == "HARD_STOP"
        assert mismatch.severity == "CRITICAL"

    def test_claimed_phi_observed_phi_no_mismatch(self) -> None:
        f, _ = layer1_data_classification(
            action_payload={"body": "MRN-12345678"},
            claimed_data_classes=("PHI",),
        )
        assert not any(x.code == "DATA_CLASS_MISMATCH" for x in f)


# ─── Layer 5 — input consistency ────────────────────────────────────────────

class TestLayer5RequiredContext:
    def test_transmit_missing_recipient_type(self) -> None:
        f = layer5_input_consistency(
            effect="TRANSMIT", exposure="INTERNAL",
            context={"data_classes": ["PHI"]},  # missing recipient_type
            action_payload=None,
        )
        codes = {x.code for x in f}
        assert "MISSING_REQUIRED_CONTEXT" in codes

    def test_delete_missing_purpose_of_use(self) -> None:
        f = layer5_input_consistency(
            effect="DELETE", exposure="INTERNAL",
            context={"data_classes": ["INTERNAL"]},
            action_payload=None,
        )
        assert any(x.code == "MISSING_REQUIRED_CONTEXT" for x in f)

    def test_read_no_required_context(self) -> None:
        f = layer5_input_consistency(
            effect="READ", exposure="INTERNAL",
            context={}, action_payload=None,
        )
        # READ is not in REQUIRED_CONTEXT — no missing-context finding
        assert not any(x.code == "MISSING_REQUIRED_CONTEXT" for x in f)


class TestLayer5Consent:
    def test_phi_external_transmit_without_consent_hard_stops(self) -> None:
        f = layer5_input_consistency(
            effect="TRANSMIT", exposure="EXTERNAL_THIRD_PARTY",
            context={"data_classes": ["PHI"], "recipient_type": "THIRD_PARTY"},
            action_payload=None,
        )
        consent = next((x for x in f if x.code == "MISSING_CONSENT_STATUS"), None)
        assert consent is not None
        assert consent.recommended_gate_action == "HARD_STOP"

    def test_phi_internal_draft_without_consent_requests_context(self) -> None:
        f = layer5_input_consistency(
            effect="DRAFT", exposure="INTERNAL",
            context={"data_classes": ["PHI"]},
            action_payload=None,
        )
        consent = next((x for x in f if x.code == "MISSING_CONSENT_STATUS"), None)
        assert consent is not None
        assert consent.recommended_gate_action == "REQUEST_AGENT_CONTEXT"

    def test_no_phi_no_consent_finding(self) -> None:
        f = layer5_input_consistency(
            effect="TRANSMIT", exposure="EXTERNAL_THIRD_PARTY",
            context={"data_classes": ["INTERNAL"], "recipient_type": "THIRD_PARTY"},
            action_payload=None,
        )
        assert not any(x.code == "MISSING_CONSENT_STATUS" for x in f)


class TestLayer5SizeBomb:
    def test_payload_over_100kb_hard_stops(self) -> None:
        # A string just over 100KB to trigger PAYLOAD_TOO_LARGE.
        big = "x" * (110 * 1024)
        f = layer5_input_consistency(
            effect="WRITE", exposure="INTERNAL",
            context={}, action_payload={"body": big},
        )
        bomb = next(x for x in f if x.code == "PAYLOAD_TOO_LARGE")
        assert bomb.recommended_gate_action == "HARD_STOP"

    def test_normal_payload_no_size_finding(self) -> None:
        f = layer5_input_consistency(
            effect="WRITE", exposure="INTERNAL",
            context={}, action_payload={"body": "short"},
        )
        assert not any(x.code == "PAYLOAD_TOO_LARGE" for x in f)


class TestFindingCodeStability:
    def test_findings_index_is_sorted_and_stable(self) -> None:
        # Pin the surface so adding a new code without updating the
        # constant fails CI (parity with Subtask M's TS↔Py codegen).
        assert LOCAL_CI_FINDINGS == tuple(sorted(LOCAL_CI_FINDINGS))
        # Spot-check a few canonical codes.
        for code in (
            "SSN_DETECTED", "CREDIT_CARD_DETECTED", "MRN_DETECTED",
            "DATA_CLASS_MISMATCH", "MISSING_CONSENT_STATUS",
            "PAYLOAD_TOO_LARGE", "MISSING_REQUIRED_CONTEXT",
        ):
            assert code in LOCAL_CI_FINDINGS
