"""Type definitions for the Rhetra SDK.

The SDK speaks the canonical-six outcome set on the wire (ALLOW, BLOCK,
MODIFY, INDETERMINATE, DATA_GAP, NEEDS_HUMAN_REVIEW). The legacy resolver
inside the gateway translates internally; consumers of the SDK never see
the legacy strings.

All dataclasses use Pydantic v2 so they validate at deserialization
time and serialize cleanly to/from snake_case JSON over the wire.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ─── Wire contract version ──────────────────────────────────────────────────

RHETRA_API_VERSION = "v2"
"""SDK build pins the major API version. Engine responses with a
different api_version (or missing it) raise RhetraVersionMismatch."""

RHETRA_SCHEMA_VERSION = "2026-05-01"
"""SDK build pins the response schema version. Informational; the
engine's schema_version is recorded on CheckResult but is NOT validated
strictly — only the major api_version triggers a version mismatch."""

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
    """A structured modification the engine returned alongside a MODIFY
    outcome. ``Client.guard_action(args=...)`` applies these to a copy
    of the caller's args; advisory ``check()`` returns them unchanged so
    the caller can apply them manually.

    Phase 14.2 / Slice A — shape aligns with the engine wire and the
    TypeScript SDK. Documented ops:

      • ``REDACT_PII`` — strip sensitive fields (delete from args)
      • ``SET``        — replace ``field`` with ``value``
      • ``REMOVE``     — delete the field
      • ``APPEND``     — coerce to list, push ``value``

    Unknown ops are passed through unchanged with a warning.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    field: str
    op: str
    reason: str | None = None
    value: Any | None = None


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

    @field_validator("modifications", mode="before")
    @classmethod
    def _coerce_legacy_modification_strings(cls, v: Any) -> Any:
        """Audit Fix 9 (2026-05-07) — widen modifications to tolerate
        legacy resolver responses.

        The Phase 14.2 wire contract says ``modifications`` is a list
        of ``{field, op, reason?, value?}`` dicts. The legacy resolver
        in rhetra-compliance still emits a ``list[str]`` on some
        MODIFY paths (Phase 8.17.5 collapses these eventually). When
        that happens, strict pydantic validation rejects the response
        and the SDK can't read its own engine.

        This validator runs in ``mode="before"``: it receives raw input
        (whatever the JSON parser produced) and replaces stray strings
        with synthetic ``Modification(field="<unknown>", op="ADVISORY",
        reason=str(item))`` so downstream consumers see a uniform shape.
        Real ``{field, op, ...}`` dicts pass through unchanged.

        The ADVISORY op signals the wrapper origin to anyone inspecting
        the result — there is no canonical "ADVISORY" engine op, so a
        callsite filtering on known ops won't accidentally apply it.
        """
        if not isinstance(v, list):
            return v
        out: list[Any] = []
        for item in v:
            if isinstance(item, str):
                out.append({
                    "field": "<unknown>",
                    "op": "ADVISORY",
                    "reason": item,
                    "value": None,
                })
            else:
                out.append(item)
        return out

    explanation: str | None = None
    reason: str | None = None
    escalation_reason: str | None = None
    disclosures: list[str] = Field(default_factory=list)

    corpus_snapshot_hash: str | None = None
    client_local_receipt_id: str | None = None
    elapsed_ms: int | None = None
    from_cache: bool = False

    # Phase 14.2 / Slice A — wire contract version stamps. The SDK pins
    # api_version; schema_version is surfaced for callers but not
    # strictly validated.
    api_version: str | None = None
    schema_version: str | None = None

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


# ─── Phase 14.2 / Slice A — guard_action enforcement objects ────────────────

class _TrackedArgs(dict[str, Any]):
    """A dict subclass that records read access on a shared tracker.

    Used by ``Client.guard_action`` on MODIFY outcomes: the caller must
    read ``approved.args`` to access the engine-modified values; the
    SDK can detect "execute returned without touching args" by checking
    the tracker. Writes are blocked — modifications come from the
    engine, not from the caller writing back into approved.args.
    """

    __slots__ = ("_tracker",)

    def __init__(self, data: dict[str, Any], tracker: dict[str, bool]) -> None:
        super().__init__(data)
        self._tracker = tracker

    def __getitem__(self, key: Any) -> Any:
        self._tracker["accessed"] = True
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        self._tracker["accessed"] = True
        return super().__contains__(key)

    def __iter__(self) -> Any:
        self._tracker["accessed"] = True
        return super().__iter__()

    def keys(self):  # type: ignore[override]
        self._tracker["accessed"] = True
        return super().keys()

    def values(self):  # type: ignore[override]
        self._tracker["accessed"] = True
        return super().values()

    def items(self):  # type: ignore[override]
        self._tracker["accessed"] = True
        return super().items()

    def get(self, key: Any, default: Any = None) -> Any:  # type: ignore[override]
        self._tracker["accessed"] = True
        return super().get(key, default)

    def __setitem__(self, key: Any, value: Any) -> None:
        # Block writes — args are read-only inside guard_action. Engine
        # mutations come from result.modifications, not from execute
        # writing back into approved.args.
        raise TypeError(
            "approved.args is read-only inside guard_action. To honor an "
            "engine-supplied modification, read the modified value via "
            "approved.args[<field>]; do not write back."
        )

    def __delitem__(self, key: Any) -> None:
        raise TypeError("approved.args is read-only inside guard_action.")


@dataclass
class ApprovedAction:
    """The handle yielded by ``Client.guard_action`` on approved outcomes.

    On ALLOW, ``args`` is the original args dict the caller supplied.
    On MODIFY, ``args`` is a tracked-dict containing the engine's
    modifications applied; reading any key flips the bypass tracker so
    the SDK can confirm the caller actually used the modified values.

    ``modifications`` is the list of engine-supplied modifications (empty
    on ALLOW). ``decision`` is the underlying CheckResult for callers
    that need the full payload.
    """

    decision_id: str | None
    outcome: Literal["ALLOW", "MODIFY"]
    args: dict[str, Any]
    modifications: list["Modification"] = field(default_factory=list)
    decision: "CheckResult | None" = None
