"""Tests for the two-tier runtime orchestrator."""

from __future__ import annotations

from rhetra.runtime import Precheck
from rhetra.runtime.precheck import LOCAL_HARD_STOP, LOCAL_PASS, REMOTE_CHECK


class TestPrecheckRouting:
    def test_low_read_internal_is_local_pass(self) -> None:
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "READ",
            "resource_type": "PATIENT_RECORD",
            "context": {"data_classes": ["INTERNAL"], "recipient_type": "INTERNAL"},
        })
        assert r.routing == LOCAL_PASS
        assert r.criticality.effect == "READ"
        assert r.criticality.exposure == "INTERNAL"

    def test_high_external_transmit_is_remote(self) -> None:
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "context": {
                "data_classes": ["PHI"], "recipient_type": "EXTERNAL_THIRD_PARTY",
                "consent_status": "OBTAINED",
            },
        })
        assert r.routing == REMOTE_CHECK

    def test_critical_delete_always_remote(self) -> None:
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "DELETE",
            "resource_type": "PATIENT_RECORD",
            "context": {"data_classes": ["INTERNAL"], "purpose_of_use": "TPO"},
        })
        assert r.routing == REMOTE_CHECK
        assert r.criticality.effect == "DELETE"


class TestLocalHardStop:
    def test_credit_card_in_export_payload_local_hard_stops(self) -> None:
        # The "definition of done" for Subtask E: a regex-detected CC# on
        # an EXPORT triggers LOCAL_HARD_STOP with no network call.
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "EXPORT",
            "resource_type": "REPORT",
            "context": {
                "data_classes": ["PUBLIC"],   # mismatch — claimed PUBLIC, observed PCI
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                "action_payload": {"body": "Card 4111 1111 1111 1111"},
            },
        })
        assert r.routing == LOCAL_HARD_STOP
        assert any(f.code == "DATA_CLASS_MISMATCH" for f in r.findings)

    def test_phi_external_transmit_without_consent_hard_stops_locally(self) -> None:
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "context": {
                "data_classes": ["PHI"],
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                # consent_status omitted on purpose
            },
        })
        assert r.routing == LOCAL_HARD_STOP
        assert any(f.code == "MISSING_CONSENT_STATUS" for f in r.findings)

    def test_payload_size_bomb_local_hard_stops(self) -> None:
        pc = Precheck()
        big = "x" * (200 * 1024)
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "READ",
            "resource_type": "PATIENT_RECORD",
            "context": {"action_payload": {"body": big}},
        })
        assert r.routing == LOCAL_HARD_STOP
        assert any(f.code == "PAYLOAD_TOO_LARGE" for f in r.findings)


class TestObservedClassReElevation:
    def test_unclaimed_phi_in_payload_re_tiers_to_remote(self) -> None:
        # Action looks LOW (READ + INTERNAL) but Layer 1 spots PHI.
        # With observed PHI the runtime must NOT silently local-pass; it
        # routes remote so the resolver can apply the law.
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "WRITE",
            "resource_type": "RECORD",
            "context": {
                "data_classes": ["INTERNAL"],
                "recipient_type": "EXTERNAL_THIRD_PARTY",
                "action_payload": {"body": "Patient MRN-12345678"},
            },
        })
        # PHI observed + EXTERNAL exposure = HIGH = REMOTE_CHECK
        assert r.routing in (REMOTE_CHECK, LOCAL_HARD_STOP)
        assert "PHI" in r.observed_data_classes


class TestMachineFixableGoesRemote:
    def test_data_gap_routes_remote_for_formal_response(self) -> None:
        # TRANSMIT requires recipient_type — without it, Layer 5 emits
        # REQUEST_AGENT_CONTEXT, and the runtime routes remote so the
        # gateway returns a formal DATA_GAP response (no synthesizing
        # the SDK side — DATA_GAP carries gateway evidence).
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "agent-1",
            "action_type": "TRANSMIT",
            "resource_type": "EMAIL",
            "context": {"data_classes": ["INTERNAL"]},  # no recipient_type
        })
        assert r.routing == REMOTE_CHECK
        assert any(f.code == "MISSING_REQUIRED_CONTEXT" for f in r.findings)


class TestShapeCacheIntegration:
    def test_medium_tier_first_call_is_remote(self) -> None:
        pc = Precheck()
        r = pc.evaluate({
            "actor_id": "x", "action_type": "WRITE", "resource_type": "RECORD",
            "context": {"data_classes": ["INTERNAL"], "recipient_type": "INTERNAL"},
        })
        assert r.routing == REMOTE_CHECK
        assert not r.from_cache

    def test_medium_tier_after_record_remote_clear_is_local_pass(self) -> None:
        pc = Precheck()
        args = {
            "actor_id": "x", "action_type": "WRITE", "resource_type": "RECORD",
            "context": {"data_classes": ["INTERNAL"], "recipient_type": "INTERNAL"},
        }
        first = pc.evaluate(args)
        pc.record_remote_clear(args, tier="MEDIUM", exposure=first.criticality.exposure)
        second = pc.evaluate(args)
        assert second.routing == LOCAL_PASS
        assert second.from_cache
        assert second.cache_hit_kind == "shape"

    def test_high_tier_remote_clear_does_not_create_shape_entry(self) -> None:
        pc = Precheck()
        args = {
            "actor_id": "x", "action_type": "TRANSMIT", "resource_type": "EMAIL",
            "context": {
                "data_classes": ["PHI"], "recipient_type": "EXTERNAL_THIRD_PARTY",
                "consent_status": "OBTAINED",
            },
        }
        # First call is remote (HIGH).
        pc.evaluate(args)
        pc.record_remote_clear(args, tier="HIGH", exposure="EXTERNAL_THIRD_PARTY")
        # Second call must STILL be remote — never serve HIGH out of cache.
        again = pc.evaluate(args)
        assert again.routing == REMOTE_CHECK
        assert not again.from_cache


class TestPerformanceBudget:
    def test_low_pass_resolves_fast(self) -> None:
        # The doc's <5ms p95 target. We measure 100 LOW reads through the
        # full Precheck pipeline (criticality + Layer 1 + Layer 5).
        import time
        pc = Precheck()
        durations: list[float] = []
        for _ in range(100):
            t0 = time.perf_counter()
            pc.evaluate({
                "actor_id": "agent-1", "action_type": "READ", "resource_type": "X",
                "context": {"data_classes": ["INTERNAL"]},
            })
            durations.append((time.perf_counter() - t0) * 1000.0)
        durations.sort()
        p95 = durations[int(len(durations) * 0.95)]
        # 5ms p95 budget — the in-process runtime has no network IO so
        # this is an overhead probe of the regex/dataclass machinery.
        assert p95 < 5.0, f"p95={p95:.2f}ms exceeds 5ms budget"
