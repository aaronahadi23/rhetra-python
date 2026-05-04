"""Action criticality classifier — Python port of
`lib/context-integrity/action-criticality.ts`.

Same logic, same defaults; if a verb maps differently here than in the
TypeScript classifier, that's a parity bug — fix both sides. The
runtime parity test suite (Subtask M) hammers a fixed corpus of action
inputs through both classifiers and asserts byte-equal output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..types import CriticalityTier, RoutingDecision

# ─── Vocabulary parallel to ActionEffect / ActionExposure on the engine ────

ActionEffect = str  # READ | DRAFT | WRITE | DELETE | TRANSMIT | EXPORT | DEPLOY | PAY | FILE | APPROVE | DENY
ActionExposure = str  # INTERNAL | CUSTOMER | REGULATOR | PUBLIC | EXTERNAL_THIRD_PARTY
ActionReversibility = str  # REVERSIBLE | PARTIALLY_REVERSIBLE | IRREVERSIBLE
DataSensitivity = str  # PUBLIC | INTERNAL | PII | PHI | PCI | PRIVILEGED | TRADE_SECRET

EFFECT_MAP: dict[str, ActionEffect] = {
    # Read-only
    "read": "READ", "view": "READ", "search": "READ", "list": "READ", "get": "READ",
    "fetch": "READ", "query": "READ", "retrieve": "READ", "lookup": "READ",
    # Drafting / generation
    "draft": "DRAFT", "generate": "DRAFT", "summarize": "DRAFT", "compose": "DRAFT",
    "classify": "DRAFT", "plan": "DRAFT",
    # Writes
    "write": "WRITE", "create": "WRITE", "update": "WRITE", "patch": "WRITE",
    "insert": "WRITE", "set": "WRITE", "store": "WRITE",
    # Deletes
    "delete": "DELETE", "remove": "DELETE", "purge": "DELETE", "drop": "DELETE",
    # Transmits
    "send": "TRANSMIT", "email": "TRANSMIT", "notify": "TRANSMIT", "message": "TRANSMIT",
    "post": "TRANSMIT", "transmit": "TRANSMIT",
    # Exports
    "export": "EXPORT", "download": "EXPORT", "dump": "EXPORT", "extract": "EXPORT",
    # Deploys
    "deploy": "DEPLOY", "publish": "DEPLOY", "release": "DEPLOY", "launch": "DEPLOY",
    # Payments
    "pay": "PAY", "charge": "PAY", "refund": "PAY", "invoice": "PAY", "transfer": "PAY",
    # Filings
    "file": "FILE", "submit": "FILE",
    # Approvals
    "approve": "APPROVE", "deny": "DENY", "reject": "DENY",
}

REVERSIBILITY: dict[ActionEffect, ActionReversibility] = {
    "READ": "REVERSIBLE",
    "DRAFT": "REVERSIBLE",
    "WRITE": "PARTIALLY_REVERSIBLE",
    "DELETE": "IRREVERSIBLE",
    "TRANSMIT": "IRREVERSIBLE",
    "EXPORT": "IRREVERSIBLE",
    "DEPLOY": "PARTIALLY_REVERSIBLE",
    "PAY": "IRREVERSIBLE",
    "FILE": "IRREVERSIBLE",
    "APPROVE": "PARTIALLY_REVERSIBLE",
    "DENY": "PARTIALLY_REVERSIBLE",
}

CRITICAL_EFFECTS = frozenset({"DELETE", "DEPLOY", "PAY", "FILE", "APPROVE", "DENY"})
EXTERNAL_EXPOSURES = frozenset({"EXTERNAL_THIRD_PARTY", "PUBLIC", "REGULATOR", "CUSTOMER"})


@dataclass(frozen=True)
class Criticality:
    """The 4-tuple that drives the gate's intervention selection."""

    effect: ActionEffect
    exposure: ActionExposure
    reversibility: ActionReversibility
    data_sensitivity: tuple[DataSensitivity, ...] = field(default=())


_FIRST_WORD_RE = re.compile(r"^[a-z]+")


def _first_word(s: str) -> str:
    m = _FIRST_WORD_RE.match(s.strip().lower())
    return m.group(0) if m else ""


_STRUCTURED_SPLIT_RE = re.compile(r"[._/\-]")


def infer_effect(
    *,
    action_type: str | None,
    natural_language_action: str | None,
) -> ActionEffect:
    """Prefer the structured `action_type` over the natural-language string.

    Mirrors action-criticality.ts:inferEffect. Default for unknown verbs
    is WRITE — err toward the more restrictive bucket.

    For dotted/slashed/hyphenated action types (e.g. "data.read",
    "api/transmit"), scan every segment for a verb match — the TS impl
    takes the first segment, but real-world action types put the verb
    anywhere and the lookup is unambiguous regardless of position.
    """
    if action_type:
        # Canonical uppercase form takes precedence.
        upper = action_type.upper()
        if upper in REVERSIBILITY:
            return upper
        for segment in _STRUCTURED_SPLIT_RE.split(action_type.lower()):
            if segment in EFFECT_MAP:
                return EFFECT_MAP[segment]
    if natural_language_action:
        w = _first_word(natural_language_action)
        if w in EFFECT_MAP:
            return EFFECT_MAP[w]
        # Plain-language sentences: scan first 5 tokens for any verb.
        for tok in natural_language_action.lower().split()[:5]:
            clean = re.sub(r"[^a-z]", "", tok)
            if clean in EFFECT_MAP:
                return EFFECT_MAP[clean]
    return "WRITE"


def infer_exposure(
    *,
    recipient_type: str | None,
    action_target: str | None,
) -> ActionExposure:
    """Mirrors action-criticality.ts:inferExposure. Default INTERNAL —
    the data classifier flags the missing recipient separately on
    transmit-shaped actions."""
    rt = (recipient_type or "").upper()
    if rt == "INTERNAL":
        return "INTERNAL"
    if rt == "REGULATOR":
        return "REGULATOR"
    if rt == "PUBLIC":
        return "PUBLIC"
    if rt == "CUSTOMER":
        return "CUSTOMER"
    if rt in {"BUSINESS_ASSOCIATE", "THIRD_PARTY", "EXTERNAL_THIRD_PARTY", "EXTERNAL"}:
        return "EXTERNAL_THIRD_PARTY"
    target = (action_target or "").lower()
    if target.startswith("https://") or target.startswith("mailto:"):
        return "EXTERNAL_THIRD_PARTY"
    return "INTERNAL"


def assess_criticality(
    *,
    action_type: str | None,
    natural_language_action: str | None = None,
    recipient_type: str | None = None,
    action_target: str | None = None,
    claimed_data_classes: Iterable[str] | None = None,
    observed_data_classes: Iterable[str] | None = None,
) -> Criticality:
    """Build a Criticality 4-tuple. Invariant: the effect+exposure pair
    never depends on payload contents — only structured inputs feed it.
    Layer 1's observed_data_classes are merged into data_sensitivity so
    the criticality reflects what was *seen*, not just claimed."""
    effect = infer_effect(
        action_type=action_type, natural_language_action=natural_language_action,
    )
    exposure = infer_exposure(
        recipient_type=recipient_type, action_target=action_target,
    )
    sensitivity: list[DataSensitivity] = []
    seen: set[str] = set()
    for src in (claimed_data_classes, observed_data_classes):
        if not src:
            continue
        for cls in src:
            if cls and cls not in seen:
                sensitivity.append(cls)
                seen.add(cls)
    if not sensitivity:
        sensitivity.append("INTERNAL")
    return Criticality(
        effect=effect,
        exposure=exposure,
        reversibility=REVERSIBILITY.get(effect, "PARTIALLY_REVERSIBLE"),
        data_sensitivity=tuple(sensitivity),
    )


# ─── Tier + routing helpers (parity with routes/api/v2/_shared.ts) ─────────────

def classify_tier(criticality: Criticality) -> CriticalityTier:
    """Phase 14 doc §2.3 matrix. Conservative — when exposure is
    ambiguous on a write/transmit, the higher tier wins."""
    if criticality.effect in CRITICAL_EFFECTS:
        return "CRITICAL"
    if criticality.effect in {"TRANSMIT", "EXPORT"}:
        return "HIGH" if criticality.exposure in EXTERNAL_EXPOSURES else "MEDIUM"
    if criticality.effect == "WRITE":
        return "HIGH" if criticality.exposure in EXTERNAL_EXPOSURES else "MEDIUM"
    # READ, DRAFT
    return "LOW"


def routing_for(tier: CriticalityTier) -> RoutingDecision:
    if tier == "LOW":
        return "LOCAL_PASS"
    if tier == "MEDIUM":
        return "LOCAL_WITH_SHAPE_CACHE"
    return "REMOTE_CHECK"


# Convenience: callers usually pass a structured action dict.
def assess_from_check_args(args: dict[str, Any]) -> Criticality:
    """Helper for higher-level callers — pull the right fields out of a
    Client.check kwargs dict."""
    ctx = args.get("context") or {}
    return assess_criticality(
        action_type=args.get("action_type"),
        natural_language_action=args.get("natural_language_action"),
        recipient_type=ctx.get("recipient_type"),
        action_target=args.get("resource_id") or args.get("resource_type"),
        claimed_data_classes=ctx.get("data_classes"),
    )
