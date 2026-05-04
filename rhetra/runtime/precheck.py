"""Two-tier runtime orchestrator.

Given a structured action, decide whether to:
  • LOCAL_PASS       — resolve in-process; emit a LocalReceipt.
  • LOCAL_HARD_STOP  — Layer 1 detected something material on a
                       LOW-tier action; refuse without a network call.
                       (Example: SSN in payload on EXPORT, even
                       though the criticality matrix says LOW.)
  • REMOTE_CHECK     — round-trip to /api/v2/check.

This is the function that gives the SDK its sub-5ms p95 on most actions.
The decision logic is intentionally simple — when in doubt, route remote.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .classifier import (
    Criticality,
    assess_criticality,
    classify_tier,
    routing_for,
)
from .local_cache import ExactCache, ShapeCache
from .local_ci import (
    LocalFinding,
    layer1_data_classification,
    layer5_input_consistency,
)

LOCAL_PASS: Literal["LOCAL_PASS"] = "LOCAL_PASS"
LOCAL_HARD_STOP: Literal["LOCAL_HARD_STOP"] = "LOCAL_HARD_STOP"
REMOTE_CHECK: Literal["REMOTE_CHECK"] = "REMOTE_CHECK"

PrecheckRouting = Literal["LOCAL_PASS", "LOCAL_HARD_STOP", "REMOTE_CHECK"]


@dataclass(frozen=True)
class PrecheckResult:
    """Full output of one precheck run."""

    routing: PrecheckRouting
    criticality: Criticality
    findings: tuple[LocalFinding, ...] = ()
    observed_data_classes: tuple[str, ...] = ()
    from_cache: bool = False
    cache_hit_kind: Literal["exact", "shape", None] = None


class Precheck:
    """Stateful precheck orchestrator. Holds the per-process exact +
    shape caches. One instance per Client (the public Client owns one
    internally)."""

    def __init__(
        self,
        *,
        exact_cache: ExactCache | None = None,
        shape_cache: ShapeCache | None = None,
    ) -> None:
        self.exact = exact_cache or ExactCache()
        self.shape = shape_cache or ShapeCache()

    # ─── Public entry ──────────────────────────────────────────────────

    def evaluate(self, args: dict[str, Any]) -> PrecheckResult:
        """Return the precheck verdict for a Client.check kwargs dict.

        Args mirror the public `Client.check` signature; the runtime
        treats unknown extra keys as opaque (forward-compat).
        """
        ctx = args.get("context") or {}

        # 1. Criticality from structured fields only — never inspects payload.
        crit = assess_criticality(
            action_type=args.get("action_type"),
            natural_language_action=args.get("natural_language_action"),
            recipient_type=ctx.get("recipient_type"),
            action_target=args.get("resource_id") or args.get("resource_type"),
            claimed_data_classes=ctx.get("data_classes"),
        )
        tier = classify_tier(crit)

        # 2. Critical tiers always go remote; no local short-circuit.
        if tier == "CRITICAL":
            return PrecheckResult(routing=REMOTE_CHECK, criticality=crit)

        # 3. Run Layer 1 on the payload (regardless of tier — we want to
        #    catch a CC# in a "READ" payload too).
        action_payload = ctx.get("action_payload")
        l1_findings, observed = layer1_data_classification(
            action_payload=action_payload,
            claimed_data_classes=tuple(ctx.get("data_classes") or ()),
        )

        # 4. Layer 1 hard-stop trumps everything: ANY HARD_STOP-recommending
        #    finding (DATA_CLASS_MISMATCH, etc.) yields LOCAL_HARD_STOP, no
        #    network call. This is the "CC# in EXPORT payload" path.
        for f in l1_findings:
            if f.recommended_gate_action == "HARD_STOP":
                return PrecheckResult(
                    routing=LOCAL_HARD_STOP, criticality=crit,
                    findings=tuple(l1_findings),
                    observed_data_classes=observed,
                )

        # 5. Re-tier with observed sensitivity (PCI, PHI elevate effective
        #    sensitivity even if not claimed).
        if "PCI" in observed or "PHI" in observed:
            # Re-classify treating the observed class as if it were claimed.
            crit = Criticality(
                effect=crit.effect, exposure=crit.exposure,
                reversibility=crit.reversibility,
                data_sensitivity=tuple(set(crit.data_sensitivity) | set(observed)),
            )
            tier = classify_tier(crit)

        # 6. Layer 5 — required context, consent, payload size.
        l5_findings = layer5_input_consistency(
            effect=crit.effect, exposure=crit.exposure,
            context=ctx, action_payload=action_payload,
            observed_data_classes=observed,
        )
        for f in l5_findings:
            if f.recommended_gate_action == "HARD_STOP":
                return PrecheckResult(
                    routing=LOCAL_HARD_STOP, criticality=crit,
                    findings=tuple(l1_findings) + tuple(l5_findings),
                    observed_data_classes=observed,
                )

        all_findings = tuple(l1_findings) + tuple(l5_findings)

        # 7. Layer 5's REQUEST_AGENT_CONTEXT is machine-fixable; route
        #    remote so the gateway emits the formal DATA_GAP response
        #    (which the SDK turns into DataGapError).
        for f in all_findings:
            if f.recommended_gate_action == "REQUEST_AGENT_CONTEXT":
                return PrecheckResult(
                    routing=REMOTE_CHECK, criticality=crit,
                    findings=all_findings,
                    observed_data_classes=observed,
                )

        # 8. HIGH tier always routes remote (per criticality matrix).
        if tier == "HIGH":
            return PrecheckResult(
                routing=REMOTE_CHECK, criticality=crit,
                findings=all_findings, observed_data_classes=observed,
            )

        # 9. MEDIUM tier — try the shape cache. If it's been cleared,
        #    treat as LOCAL_PASS; otherwise REMOTE_CHECK once to seed.
        if tier == "MEDIUM":
            if self.shape.is_shape_cleared(
                action_type=str(args.get("action_type") or ""),
                resource_type=str(args.get("resource_type") or ""),
                tier=tier, exposure=crit.exposure,
            ):
                return PrecheckResult(
                    routing=LOCAL_PASS, criticality=crit,
                    findings=all_findings, observed_data_classes=observed,
                    from_cache=True, cache_hit_kind="shape",
                )
            return PrecheckResult(
                routing=REMOTE_CHECK, criticality=crit,
                findings=all_findings, observed_data_classes=observed,
            )

        # 10. LOW tier with no findings → LOCAL_PASS.
        return PrecheckResult(
            routing=LOCAL_PASS, criticality=crit,
            findings=all_findings, observed_data_classes=observed,
        )

    # ─── Cache management hooks (used by Client after a remote ALLOW) ───

    def record_remote_clear(
        self, args: dict[str, Any], tier: str, exposure: str,
    ) -> None:
        """The Client calls this after a remote check returns ALLOW —
        it lets a future identical call hit the shape cache instead of
        round-tripping again."""
        if tier in ("LOW", "MEDIUM"):
            self.shape.mark_shape_cleared(
                action_type=str(args.get("action_type") or ""),
                resource_type=str(args.get("resource_type") or ""),
                tier=tier, exposure=exposure,
            )

    def store_exact_result(self, args: dict[str, Any], result: Any) -> None:
        """Store an exact-input cache entry. Caller's choice — we never
        auto-cache a remote response."""
        self.exact.store(args, result)

    def lookup_exact(self, args: dict[str, Any]) -> Any:
        return self.exact.lookup(args)


class _ForceRemotePrecheck(Precheck):
    """Test helper. Always returns REMOTE_CHECK so tests that exercise
    transport behavior aren't short-circuited by the runtime."""

    def evaluate(self, args: dict[str, Any]) -> PrecheckResult:
        # Compute criticality but skip Layer 1 / 5 — we just need a tier.
        from .classifier import assess_criticality
        ctx = args.get("context") or {}
        crit = assess_criticality(
            action_type=args.get("action_type"),
            natural_language_action=args.get("natural_language_action"),
            recipient_type=ctx.get("recipient_type"),
            action_target=args.get("resource_id") or args.get("resource_type"),
            claimed_data_classes=ctx.get("data_classes"),
        )
        return PrecheckResult(routing=REMOTE_CHECK, criticality=crit)
