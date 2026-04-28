"""Rhetra SDK — durable governance for autonomous agents.

See docs.rhetra.io/quickstart for the 10-minute integration tutorial.
"""

from __future__ import annotations

# __version__ MUST be defined before client.py is imported — client.py
# imports it back into its module namespace for use in the User-Agent
# header. Defining it first avoids the circular-import edge case.
__version__ = "0.1.0a1"

from .client import AsyncClient, Client
from .exceptions import (
    BlockedError,
    DataGapError,
    HumanReviewRequired,
    IndeterminateError,
    InvalidApiKeyError,
    RhetraError,
    RhetraUnavailableError,
)
from .types import (
    ActionType,
    CanonicalOutcome,
    CheckRequest,
    CheckResult,
    ContextRequest,
    CriticalityTier,
    Finding,
    LocalReceipt,
    Modification,
    RoutingDecision,
    UnavailablePolicy,
)

__all__ = [
    "ActionType",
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
    "RhetraError",
    "RhetraUnavailableError",
    "RoutingDecision",
    "UnavailablePolicy",
    "__version__",
]
