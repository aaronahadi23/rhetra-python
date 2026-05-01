"""Rhetra SDK — durable governance for autonomous agents.

See docs.rhetra.io/quickstart for the 10-minute integration tutorial.
"""

from __future__ import annotations

# __version__ MUST be defined before client.py is imported — client.py
# imports it back into its module namespace for use in the User-Agent
# header. Defining it first avoids the circular-import edge case.
__version__ = "0.1.0a3"

from .client import AsyncClient, Client
from .exceptions import (
    BlockedError,
    DataGapError,
    HumanReviewRequired,
    IndeterminateError,
    InvalidApiKeyError,
    RhetraError,
    RhetraMutationBypassed,
    RhetraUnavailableError,
    RhetraVersionMismatch,
)
from .types import (
    ActionType,
    ApprovedAction,
    CanonicalOutcome,
    CheckRequest,
    CheckResult,
    ContextRequest,
    CriticalityTier,
    Finding,
    LocalReceipt,
    Modification,
    RHETRA_API_VERSION,
    RHETRA_SCHEMA_VERSION,
    RoutingDecision,
    UnavailablePolicy,
)

__all__ = [
    "ActionType",
    "ApprovedAction",
    "AsyncClient",
    "BlockedError",
    "CanonicalOutcome",
    "CheckRequest",
    "CheckResult",
    "Client",
    "ContextRequest",
    "CriticalityTier",
    "DataGapError",
    "Finding",
    "HumanReviewRequired",
    "IndeterminateError",
    "InvalidApiKeyError",
    "LocalReceipt",
    "Modification",
    "RHETRA_API_VERSION",
    "RHETRA_SCHEMA_VERSION",
    "RhetraError",
    "RhetraMutationBypassed",
    "RhetraUnavailableError",
    "RhetraVersionMismatch",
    "RoutingDecision",
    "UnavailablePolicy",
    "__version__",
]
