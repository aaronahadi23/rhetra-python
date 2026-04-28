"""Exception hierarchy for the Rhetra SDK.

Every exception either carries the full :class:`CheckResult` so callers can
inspect findings/modifications/context_requests, or — for transport-level
failures — wraps the underlying transport exception.

Hierarchy:

    RhetraError                        — base; everything inherits from here
    ├── BlockedError                   — outcome=BLOCK
    ├── DataGapError                   — outcome=DATA_GAP
    ├── HumanReviewRequired            — outcome=NEEDS_HUMAN_REVIEW
    ├── IndeterminateError             — outcome=INDETERMINATE
    ├── RhetraUnavailableError         — gateway unreachable / 5xx
    │   └── DurableEvidenceWriteError  — gateway returned 503 (no decision emitted)
    ├── InvalidApiKeyError             — 401 from gateway
    └── RhetraConfigError              — programmer error: bad client config
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .types import CheckResult, ContextRequest, Finding, Modification


class RhetraError(Exception):
    """Base class for every exception this SDK raises."""


# ─── Decision-driven exceptions ─────────────────────────────────────────────

class _DecisionError(RhetraError):
    """Internal base for exceptions that wrap a CheckResult. Never raised
    directly — pick a subclass that matches the outcome."""

    def __init__(self, result: CheckResult, message: str | None = None) -> None:
        self.result = result
        self.findings: list[Finding] = list(result.findings)
        super().__init__(message or self._default_message(result))

    @staticmethod
    def _default_message(result: CheckResult) -> str:
        first = result.findings[0].message if result.findings else None
        return first or result.reason or f"Rhetra outcome: {result.outcome}"

    @property
    def decision_id(self) -> str | None:
        return self.result.decision_id

    @property
    def ci_receipt_id(self) -> str | None:
        return self.result.ci_receipt_id


class BlockedError(_DecisionError):
    """Action was BLOCKED by the resolver. Findings carry the citation chain."""


class DataGapError(_DecisionError):
    """Resolver needs additional context fields before it can decide.

    The :attr:`context_requests` attribute lists the specific fields the
    agent should resubmit with. This is *machine-fixable* — no human in
    the loop required.
    """

    def __init__(self, result: CheckResult, message: str | None = None) -> None:
        super().__init__(result, message)
        self.context_requests: list[ContextRequest] = list(result.context_requests)
        self.missing_fields: list[str] = list(result.missing_fields)


class HumanReviewRequired(_DecisionError):
    """The CI gate hard-stopped the request. A human must review before retry."""


class IndeterminateError(_DecisionError):
    """The resolver could not reach a deterministic verdict on the available
    evidence. Distinct from DATA_GAP — there is no single missing field; the
    underlying compliance question itself is unresolved."""


# ─── Transport-driven exceptions ────────────────────────────────────────────

class RhetraUnavailableError(RhetraError):
    """Gateway is unreachable or returned an error. Details on the underlying
    failure are in :attr:`cause`. The SDK does NOT synthesize an
    INDETERMINATE outcome on transport failure (network failure is not legal
    indeterminacy — see Phase 14 doc §5.4)."""

    def __init__(self, message: str, *, cause: BaseException | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class DurableEvidenceWriteError(RhetraUnavailableError):
    """Gateway returned 503 because it could not write a durable evidence row
    (ContextIntegrityReceipt or DecisionLog) for this request. No decision
    was emitted; the caller should retry with backoff."""


class InvalidApiKeyError(RhetraError):
    """Gateway rejected the API key (401). Check the key is correct, not
    revoked, and matches the environment (live vs test)."""


# ─── Programmer-error exceptions ────────────────────────────────────────────

class RhetraConfigError(RhetraError):
    """The SDK was constructed with invalid or contradictory configuration.

    Examples:
      • api_key omitted entirely
      • unavailable_policy="allow_dev_only" while RHETRA_ENV=production
      • base_url that is not a valid http(s) URL
    """
