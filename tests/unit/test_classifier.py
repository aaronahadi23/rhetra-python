"""Tests for the action criticality classifier (Python port parity)."""

from __future__ import annotations

from rhetra.runtime.classifier import (
    Criticality,
    EFFECT_MAP,
    REVERSIBILITY,
    assess_criticality,
    classify_tier,
    infer_effect,
    infer_exposure,
    routing_for,
)


class TestInferEffect:
    def test_canonical_action_type_passthrough(self) -> None:
        assert infer_effect(action_type="TRANSMIT", natural_language_action=None) == "TRANSMIT"
        assert infer_effect(action_type="DELETE", natural_language_action=None) == "DELETE"

    def test_lowercase_verb_in_action_type(self) -> None:
        assert infer_effect(action_type="read", natural_language_action=None) == "READ"

    def test_dotted_action_type_uses_head(self) -> None:
        assert infer_effect(action_type="data.read", natural_language_action=None) == "READ"

    def test_natural_language_first_word_wins_when_action_type_absent(self) -> None:
        assert infer_effect(action_type=None, natural_language_action="email customer") == "TRANSMIT"

    def test_natural_language_scans_first_5_tokens(self) -> None:
        assert infer_effect(
            action_type=None, natural_language_action="please go ahead and delete the file",
        ) == "DELETE"

    def test_default_to_write_for_unknown_verb(self) -> None:
        assert infer_effect(action_type="bingo", natural_language_action=None) == "WRITE"

    def test_every_canonical_effect_has_reversibility(self) -> None:
        for v in EFFECT_MAP.values():
            assert v in REVERSIBILITY


class TestInferExposure:
    def test_internal_recipient(self) -> None:
        assert infer_exposure(recipient_type="INTERNAL", action_target=None) == "INTERNAL"

    def test_third_party_synonyms_map_to_external(self) -> None:
        for syn in ("THIRD_PARTY", "EXTERNAL_THIRD_PARTY", "BUSINESS_ASSOCIATE", "EXTERNAL"):
            assert infer_exposure(recipient_type=syn, action_target=None) == "EXTERNAL_THIRD_PARTY"

    def test_https_target_marks_external(self) -> None:
        assert infer_exposure(recipient_type=None, action_target="https://example.com") == "EXTERNAL_THIRD_PARTY"

    def test_mailto_target_marks_external(self) -> None:
        assert infer_exposure(recipient_type=None, action_target="mailto:foo@bar.com") == "EXTERNAL_THIRD_PARTY"

    def test_default_internal(self) -> None:
        assert infer_exposure(recipient_type=None, action_target=None) == "INTERNAL"


class TestAssessCriticality:
    def test_phi_external_transmit_full_tuple(self) -> None:
        c = assess_criticality(
            action_type="TRANSMIT", recipient_type="EXTERNAL_THIRD_PARTY",
            claimed_data_classes=["PHI"],
        )
        assert c.effect == "TRANSMIT"
        assert c.exposure == "EXTERNAL_THIRD_PARTY"
        assert c.reversibility == "IRREVERSIBLE"
        assert "PHI" in c.data_sensitivity

    def test_internal_default_when_no_data_classes(self) -> None:
        c = assess_criticality(action_type="READ")
        assert c.data_sensitivity == ("INTERNAL",)

    def test_observed_classes_merged_with_claimed(self) -> None:
        c = assess_criticality(
            action_type="TRANSMIT",
            claimed_data_classes=["PUBLIC"],
            observed_data_classes=["PHI"],
        )
        assert "PHI" in c.data_sensitivity
        assert "PUBLIC" in c.data_sensitivity


class TestClassifyTier:
    def test_read_internal_low(self) -> None:
        c = Criticality("READ", "INTERNAL", "REVERSIBLE", ("INTERNAL",))
        assert classify_tier(c) == "LOW"

    def test_read_external_still_low(self) -> None:
        # READ is informational — exposure doesn't elevate it.
        c = Criticality("READ", "EXTERNAL_THIRD_PARTY", "REVERSIBLE", ("PHI",))
        assert classify_tier(c) == "LOW"

    def test_transmit_external_high(self) -> None:
        c = Criticality("TRANSMIT", "EXTERNAL_THIRD_PARTY", "IRREVERSIBLE", ("PHI",))
        assert classify_tier(c) == "HIGH"

    def test_transmit_internal_medium(self) -> None:
        c = Criticality("TRANSMIT", "INTERNAL", "IRREVERSIBLE", ("INTERNAL",))
        assert classify_tier(c) == "MEDIUM"

    def test_delete_critical_regardless_of_exposure(self) -> None:
        c_int = Criticality("DELETE", "INTERNAL", "IRREVERSIBLE", ("INTERNAL",))
        c_ext = Criticality("DELETE", "EXTERNAL_THIRD_PARTY", "IRREVERSIBLE", ("INTERNAL",))
        assert classify_tier(c_int) == "CRITICAL"
        assert classify_tier(c_ext) == "CRITICAL"

    def test_pay_critical(self) -> None:
        c = Criticality("PAY", "EXTERNAL_THIRD_PARTY", "IRREVERSIBLE", ("PCI",))
        assert classify_tier(c) == "CRITICAL"

    def test_write_internal_medium(self) -> None:
        c = Criticality("WRITE", "INTERNAL", "PARTIALLY_REVERSIBLE", ("INTERNAL",))
        assert classify_tier(c) == "MEDIUM"

    def test_export_customer_high(self) -> None:
        c = Criticality("EXPORT", "CUSTOMER", "IRREVERSIBLE", ("PII",))
        assert classify_tier(c) == "HIGH"


class TestRoutingFor:
    def test_low_pass(self) -> None: assert routing_for("LOW") == "LOCAL_PASS"
    def test_medium_shape(self) -> None: assert routing_for("MEDIUM") == "LOCAL_WITH_SHAPE_CACHE"
    def test_high_remote(self) -> None: assert routing_for("HIGH") == "REMOTE_CHECK"
    def test_critical_remote(self) -> None: assert routing_for("CRITICAL") == "REMOTE_CHECK"
