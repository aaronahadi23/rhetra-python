"""Local CI Layers 1 + 5 — Python port of patterns.ts + input-consistency.ts.

This module is the parity-critical surface: every regex here MUST match
the engine-side TypeScript regex byte-for-byte (modulo flag conventions).
The Subtask M parity test suite hammers both runtimes against the same
fixture corpus and asserts equal results.

Layers 2 (actor identity) and 4 (workflow context) are NOT ported — they
require DB lookups (registered actor table, session store) and
necessarily run on the gateway. The two-tier runtime falls through to a
remote check whenever a HIGH-tier action would have triggered them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

LayerName = Literal["DATA_CLASSIFICATION", "INPUT_CONSISTENCY"]

# ─── Constants pulled in lockstep with patterns.ts ──────────────────────────

MAX_PAYLOAD_BYTES = 100 * 1024  # 100 KB — same as input-consistency.ts

MEDICAL_CONTEXT_RE = re.compile(
    r"\b(patient|diagnosis|diagnosed|MRN|medical record|prescription|medication|"
    r"prescribed|ICD|CPT|procedure code|HIPAA|PHI|treatment|hospital|clinic|care plan)\b",
    re.IGNORECASE,
)


# ─── Pattern definitions (parity with patterns.ts) ──────────────────────────

@dataclass(frozen=True)
class _Pattern:
    pid: str
    classification: str  # PII | PHI | PCI | INTERNAL
    re: re.Pattern[str]
    contextual: bool = False
    luhn: bool = False


# Note: Python re does not support all PCRE constructs exactly the same way
# as ECMAScript regex. Keep these regexes simple enough that the byte
# semantics line up — the parity tests in Subtask M will catch divergence.

PATTERNS: tuple[_Pattern, ...] = (
    _Pattern(
        pid="SSN",
        classification="PII",
        re=re.compile(r"\b(?!000|666|9\d{2})\d{3}[-\s]?(?!00)\d{2}[-\s]?(?!0000)\d{4}\b"),
    ),
    _Pattern(
        pid="EMAIL",
        classification="PII",
        re=re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE),
    ),
    _Pattern(
        pid="PHONE_US",
        classification="PII",
        re=re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b"),
    ),
    _Pattern(
        pid="MRN",
        classification="PHI",
        re=re.compile(r"\bMRN[:\s-]?(\d{6,12})\b", re.IGNORECASE),
    ),
    _Pattern(
        pid="CREDIT_CARD",
        classification="PCI",
        re=re.compile(r"\b(?:\d[ -]?){13,19}\b"),
        luhn=True,
    ),
    _Pattern(
        pid="DOB_ISO",
        classification="PII",
        re=re.compile(r"\b(?:19|20)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b"),
    ),
    _Pattern(
        pid="ICD10",
        classification="PHI",
        re=re.compile(r"\b[A-TV-Z][0-9][0-9AB](?:\.[0-9A-Z]{1,4})?\b"),
        contextual=True,
    ),
    _Pattern(
        pid="CPT",
        classification="PHI",
        re=re.compile(r"\b\d{5}\b"),
        contextual=True,
    ),
)


def _luhn_valid(raw: str) -> bool:
    digits = [c for c in raw if c.isdigit()]
    if not (13 <= len(digits) <= 19):
        return False
    total = 0
    alt = False
    for d_ch in reversed(digits):
        d = ord(d_ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _redact(pid: str, raw: str) -> str:
    if pid == "SSN":
        return "***-**-" + raw[-4:]
    if pid == "EMAIL":
        at = raw.find("@")
        return raw[0] + "***" + (raw[at:] if at >= 0 else "")
    if pid == "PHONE_US":
        return "***-***-" + raw[-4:]
    if pid == "MRN":
        return "MRN-***" + raw[-3:]
    if pid == "CREDIT_CARD":
        digits = "".join(c for c in raw if c.isdigit())
        return "****-****-****-" + digits[-4:]
    if pid == "DOB_ISO":
        return "****-**-**"
    if pid == "ICD10":
        return raw[0] + "**." + "*" * max(0, len(raw) - 3)
    if pid == "CPT":
        return "*****"
    return "***"


# ─── Findings ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class LocalFinding:
    code: str
    severity: Literal["INFO", "WARN", "CRITICAL"]
    message: str
    field_path: str | None = None
    sample_redacted: str | None = None
    recommended_gate_action: str = "PROCEED"
    layer: LayerName = "DATA_CLASSIFICATION"


# ─── Layer 1 — data classification ─────────────────────────────────────────

# Sensitivity ordering: higher index = more sensitive.
_SENS_ORDER: dict[str, int] = {
    "PUBLIC": 0, "INTERNAL": 1, "PII": 2, "PHI": 3, "PCI": 3,
    "PRIVILEGED": 4, "TRADE_SECRET": 4,
}


def _walk_strings(value: Any, path: str = "$") -> list[tuple[str, str]]:
    """Yield (field_path, string_value) for every string in a JSON-shaped dict."""
    out: list[tuple[str, str]] = []
    if isinstance(value, str):
        out.append((path, value))
    elif isinstance(value, dict):
        for k, v in value.items():
            out.extend(_walk_strings(v, f"{path}.{k}"))
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            out.extend(_walk_strings(v, f"{path}[{i}]"))
    return out


def layer1_data_classification(
    *,
    action_payload: Any,
    claimed_data_classes: tuple[str, ...] = (),
) -> tuple[list[LocalFinding], tuple[str, ...]]:
    """Scan the action payload for known sensitive patterns. Returns
    (findings, observed_data_classes). Observed classes are the upgraded
    sensitivity labels the Layer 1 scan saw — these may differ from
    claimed_data_classes (mismatch is what Layer 5 flags).
    """
    findings: list[LocalFinding] = []
    observed: set[str] = set()

    if action_payload is None:
        return findings, tuple(observed)

    targets = _walk_strings(action_payload)
    for path, text in targets:
        in_medical = bool(MEDICAL_CONTEXT_RE.search(text))
        for pat in PATTERNS:
            for m in pat.re.finditer(text):
                raw = m.group(0)
                if pat.luhn and not _luhn_valid(raw):
                    continue
                if pat.contextual and not in_medical:
                    # Ambiguous (e.g. plain 5-digit number) — record as INTERNAL
                    findings.append(LocalFinding(
                        code=f"AMBIGUOUS_{pat.pid}",
                        severity="INFO",
                        message=f"Ambiguous {pat.pid}-shaped token (no medical context)",
                        field_path=path,
                        sample_redacted=_redact(pat.pid, raw),
                        recommended_gate_action="PROCEED",
                    ))
                    continue
                cls = pat.classification
                observed.add(cls)
                # Severity scales with class — PCI/PHI are CRITICAL on
                # external transmits; that elevation happens in the
                # caller (precheck.py) once the action criticality
                # tuple is known.
                findings.append(LocalFinding(
                    code=f"{pat.pid}_DETECTED",
                    severity="WARN" if cls in ("PII", "INTERNAL") else "CRITICAL",
                    message=f"{pat.pid} pattern detected — classified as {cls}",
                    field_path=path,
                    sample_redacted=_redact(pat.pid, raw),
                    recommended_gate_action="PROCEED_WITH_WARNING" if cls == "PII" else "SOFT_ESCALATE",
                ))

    # Sensitivity-mismatch finding: claimed PUBLIC but observed PII/PHI/PCI
    if claimed_data_classes:
        claimed_top = max(
            (_SENS_ORDER.get(c, 0) for c in claimed_data_classes), default=0,
        )
        observed_top = max((_SENS_ORDER.get(c, 0) for c in observed), default=0)
        if observed_top > claimed_top:
            findings.append(LocalFinding(
                code="DATA_CLASS_MISMATCH",
                severity="CRITICAL",
                message=(
                    f"Claimed {sorted(claimed_data_classes)} but observed "
                    f"{sorted(observed)}"
                ),
                recommended_gate_action="HARD_STOP",
            ))

    return findings, tuple(sorted(observed))


# ─── Layer 5 — input consistency ───────────────────────────────────────────

REQUIRED_CONTEXT: dict[str, tuple[str, ...]] = {
    "DELETE": ("data_classes", "purpose_of_use"),
    "TRANSMIT": ("data_classes", "recipient_type"),
    "EXPORT": ("data_classes", "recipient_type"),
    "PAY": ("recipient_type", "purpose_of_use"),
    "FILE": ("data_classes", "jurisdiction", "entity_jurisdiction"),
    "DEPLOY": ("data_classes",),
}

PHI_CONSENT_REQUIRED_EFFECTS = frozenset({"DRAFT", "TRANSMIT", "EXPORT", "FILE"})


def _payload_size(payload: Any) -> int:
    if payload is None:
        return 0
    import json
    try:
        return len(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return 0


def layer5_input_consistency(
    *,
    effect: str,
    exposure: str,
    context: dict[str, Any],
    action_payload: Any,
    observed_data_classes: tuple[str, ...] = (),
) -> list[LocalFinding]:
    """Required-context + size + consent checks. Findings here typically
    recommend REQUEST_AGENT_CONTEXT (machine-fixable) or HARD_STOP for
    payload-size violations."""
    findings: list[LocalFinding] = []

    # Required context per action effect
    missing: list[str] = []
    for required in REQUIRED_CONTEXT.get(effect, ()):
        if required not in context or context[required] in (None, "", []):
            missing.append(required)
    if missing:
        findings.append(LocalFinding(
            code="MISSING_REQUIRED_CONTEXT",
            severity="WARN",
            message=f"Missing required context for {effect}: {missing}",
            recommended_gate_action="REQUEST_AGENT_CONTEXT",
            layer="INPUT_CONSISTENCY",
        ))

    # Consent required when PHI is in scope on transmit-family actions
    if (effect in PHI_CONSENT_REQUIRED_EFFECTS
        and ("PHI" in observed_data_classes
             or "PHI" in (context.get("data_classes") or []))
        and not context.get("consent_status")):
        if effect in {"TRANSMIT", "EXPORT"} and exposure != "INTERNAL":
            findings.append(LocalFinding(
                code="MISSING_CONSENT_STATUS",
                severity="CRITICAL",
                message="PHI external transmit requires consent_status",
                recommended_gate_action="HARD_STOP",
                layer="INPUT_CONSISTENCY",
            ))
        else:
            findings.append(LocalFinding(
                code="MISSING_CONSENT_STATUS",
                severity="WARN",
                message="PHI action requires consent_status",
                recommended_gate_action="REQUEST_AGENT_CONTEXT",
                layer="INPUT_CONSISTENCY",
            ))

    # Payload size bomb — anything over MAX_PAYLOAD_BYTES gets a hard stop
    size = _payload_size(action_payload)
    if size > MAX_PAYLOAD_BYTES:
        findings.append(LocalFinding(
            code="PAYLOAD_TOO_LARGE",
            severity="CRITICAL",
            message=f"Action payload {size} bytes exceeds {MAX_PAYLOAD_BYTES}",
            recommended_gate_action="HARD_STOP",
            layer="INPUT_CONSISTENCY",
        ))

    return findings


# ─── Public re-export of the canonical finding-code list ────────────────────

LOCAL_CI_FINDINGS: tuple[str, ...] = tuple(sorted({
    "DATA_CLASS_MISMATCH",
    "MISSING_CONSENT_STATUS",
    "MISSING_REQUIRED_CONTEXT",
    "PAYLOAD_TOO_LARGE",
    *(f"{p.pid}_DETECTED" for p in PATTERNS),
    *(f"AMBIGUOUS_{p.pid}" for p in PATTERNS if p.contextual),
}))
