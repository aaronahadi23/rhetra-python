"""Type definitions for the Rhetra SDK.

The SDK speaks the canonical-six outcome set on the wire (ALLOW, BLOCK,
MODIFY, INDETERMINATE, DATA_GAP, NEEDS_HUMAN_REVIEW). The legacy resolver
inside the gateway translates internally; consumers of the SDK never see
the legacy strings.

All dataclasses use Pydantic v2 so they validate at deserialization
time and serialize cleanly to/from snake_case JSON over the wire.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ─── Enums (as Literal types — Pydantic validates the value set) ────────────

ActionType = Literal[
    "READ", "WRITE", "DELETE", "TRANSMIT", "EXPORT",
    "DEPLOY", "PAY", "FILE", "APPROVE", "DENY", "DRAFT",
]
"""Canonical action verb. Matches lib/context-integrity/types.ts ActionEffect."""

CanonicalOutcome = Literal[
    "ALLOW", "BLOCK", "MODIFY", "INDETERMINATE", "DATA_GAP", "NEEDS_HUMAN_REVIEW",
]
"""The six outcomes any /api/v2/check response will land on."""

CriticalityTier = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
"""Action criticality matrix tier — see Phase 14 doc §2.3."""

RoutingDecision = Literal[
    "LOCAL_PASS", "LOCAL_WITH_SHAPE_CACHE", "REMOTE_CHECK",
    "LOCAL_HARD_STOP",
]
"""Two-tier runtime routing decision (Subtask E)."""

UnavailablePolicy = Literal["raise", "block", "allow_dev_only"]
"""Network-failure policy. `raise` is the default and the only safe production
value. `allow_dev_only` refuses to run when RHETRA_ENV=production."""

# ─── Findings + sub-objects ─────────────────────────────────────────────────

class Finding(BaseModel):
    """A single CI-layer finding. Findings are evidence, not advice — every
    finding tells the agent what was observed and what intervention it would
    warrant on its own. The gate aggregates with most-restrictive-wins."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    code: str
    severity: Literal["INFO", "WARN", "CRITICAL"]
    message: str
    field_path: str | None = None
    sample_redacted: str | None = None
    recommended_gate_action: str = Field(default="PROCEED")


class ContextRequest(BaseModel):
    """A specific field the gate is requesting from the agent before
    re-submitting. Populated when outcome == DATA_GAP."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    field: str
    reason: str


class Modification(BaseModel):
    """A modification the resolver suggests applying before the action proceeds.
    The SDK never auto-applies; the caller decides whether to accept.

    The wire serializes a modification as a free-form string today; richer
    structured modifications land in 0.1.0a3.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    description: str
    field_path: str | None = None
    original: str | None = None
    proposed: str | None = None


# ─── Request ────────────────────────────────────────────────────────────────

class CheckRequest(BaseModel):
    """A structured action describing what the agent is about to do.

    Per Phase 14 doc §5.5: the decision key is the structured tuple
    (action_type, resource_type, context). natural_language_action is
    contextual only — the resolver does NOT use it to determine intent.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    actor_id: str
    action_type: ActionType
    resource_type: str
    resource_id: str | None = None
    natural_language_action: str | None = None
    jurisdiction: str | list[str]
    domains: list[str]
    context: dict[str, Any] = Field(default_factory=dict)
    organization_id: str | None = None
    workflow_id: str | None = None
    client_local_receipt_id: str | None = None


# ─── Response ───────────────────────────────────────────────────────────────

class CheckResult(BaseModel):
    """The result of a single /api/v2/check round-trip OR a local-pass.

    The `routing` field tells the caller which path produced this result —
    for local passes, decision_id and ci_receipt_id are None and the
    local_receipt_id is the only surviving identifier.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    outcome: CanonicalOutcome
    routing: RoutingDecision = "REMOTE_CHECK"

    decision_id: str | None = None
    ci_receipt_id: str | None = None
    decision_log_id: str | None = None
    local_receipt_id: str | None = None

    ci_intervention: str | None = None
    tier: CriticalityTier | None = None
    routing_recommendation: RoutingDecision | None = None

    findings: list[Finding] = Field(default_factory=list)
    context_requests: list[ContextRequest] = Field(default_factory=list)
    modifications: list[Modification] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)

    explanation: str | None = None
    reason: str | None = None
    escalation_reason: str | None = None
    disclosures: list[str] = Field(default_factory=list)

    corpus_snapshot_hash: str | None = None
    client_local_receipt_id: str | None = None
    elapsed_ms: int | None = None
    from_cache: bool = False

    # ─── Convenience helpers ──────────────────────────────────────────

    @property
    def allowed(self) -> bool:
        """True when the action may proceed as-is."""
        return self.outcome == "ALLOW"

    @property
    def blocked(self) -> bool:
        """True when the action must NOT proceed."""
        return self.outcome in ("BLOCK", "NEEDS_HUMAN_REVIEW", "INDETERMINATE")

    @property
    def needs_more_context(self) -> bool:
        """True when the agent should resubmit with the missing fields."""
        return self.outcome == "DATA_GAP"

    def enforce(self) -> CheckResult:
        """Raise an exception if the outcome is not actionable; otherwise
        return self for chaining.

        - ALLOW   → return self
        - MODIFY  → return self (caller chooses whether to apply modifications)
        - DATA_GAP → raise DataGapError
        - BLOCK   → raise BlockedError
        - NEEDS_HUMAN_REVIEW → raise HumanReviewRequired
        - INDETERMINATE → raise IndeterminateError
        """
        # Imported inside the method to avoid the circular import:
        # exceptions.py imports types for typing only; runtime import here.
        from .exceptions import (
            BlockedError,
            DataGapError,
            HumanReviewRequired,
            IndeterminateError,
        )

        if self.outcome in ("ALLOW", "MODIFY"):
            return self
        if self.outcome == "DATA_GAP":
            raise DataGapError(self)
        if self.outcome == "NEEDS_HUMAN_REVIEW":
            raise HumanReviewRequired(self)
        if self.outcome == "INDETERMINATE":
            raise IndeterminateError(self)
        # BLOCK
        raise BlockedError(self)


# ─── Local receipt (Subtask E uploads these in batches) ─────────────────────

class LocalReceipt(BaseModel):
    """Evidence row for an action that resolved locally without round-tripping
    to the gateway. Subtask E populates these and batches them to
    POST /api/v2/receipts/batch.

    The shape MUST match what the gateway accepts — see routes/api/v2/receipts.ts
    on the engine side.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    client_local_receipt_id: str
    actor_id: str
    action_type: str
    resource_type: str | None = None
    action_criticality: str | None = None
    criticality_tier: CriticalityTier
    policy_bundle_version: str
    sdk_version: str
    action_input_hash: str
    occurred_at: str  # ISO-8601 UTC timestamp
