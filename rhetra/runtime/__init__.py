"""Two-tier runtime — the heart of the SDK.

Most agent actions are LOW-criticality reads against internal data. The
runtime classifies each action, runs Layer 1 (regex) + Layer 5 (shape)
locally, checks an exact-input cache, and only routes to the remote
gateway for material/HIGH/CRITICAL actions or on cache miss.

Public surface for SDK consumers is :class:`rhetra.Client.check`; this
package is internal.
"""

from __future__ import annotations

from .classifier import assess_criticality, classify_tier, routing_for
from .local_cache import ExactCache, ShapeCache
from .local_ci import (
    LOCAL_CI_FINDINGS,
    LayerName,
    LocalFinding,
    layer1_data_classification,
    layer5_input_consistency,
)
from .precheck import (
    LOCAL_PASS,
    LOCAL_HARD_STOP,
    REMOTE_CHECK,
    PrecheckResult,
    Precheck,
)

__all__ = [
    "ExactCache",
    "LOCAL_CI_FINDINGS",
    "LOCAL_HARD_STOP",
    "LOCAL_PASS",
    "LayerName",
    "LocalFinding",
    "Precheck",
    "PrecheckResult",
    "REMOTE_CHECK",
    "ShapeCache",
    "assess_criticality",
    "classify_tier",
    "layer1_data_classification",
    "layer5_input_consistency",
    "routing_for",
]
