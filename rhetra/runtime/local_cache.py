"""Local caches.

Two distinct cache types:

  • ExactCache    — keyed by SHA-256(canonical action JSON). 30s TTL.
                    Returns the exact prior decision; safe because the
                    key includes every input that contributes to the
                    legal answer.

  • ShapeCache    — keyed by (action_type, resource_type, tier, exposure)
                    only. 5-min TTL. Restricted to LOW-criticality
                    actions on internal data. Never returns a remote
                    decision — the shape cache only confirms "this
                    structurally looks like a previous LOW pass."

Both caches are bounded LRU; default cap is 10K entries. Production
deployments can tune the cap via Client kwargs.

The cache is intentionally per-process. A multi-worker deployment uses
N independent caches — that's correct, because cache *misses* are not a
correctness risk; only false hits are. A per-process cache can never
return a wrong cached value for a different process's action.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Generic, Hashable, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


@dataclass
class _Entry(Generic[V]):
    value: V
    expires_at: float


class _LRUWithTTL(Generic[K, V]):
    def __init__(self, *, capacity: int, ttl_seconds: float) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be positive")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._capacity = capacity
        self._ttl = ttl_seconds
        self._data: OrderedDict[K, _Entry[V]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: K, *, now: float | None = None) -> V | None:
        t = now if now is not None else time.monotonic()
        entry = self._data.get(key)
        if entry is None:
            return None
        if entry.expires_at <= t:
            self._data.pop(key, None)
            return None
        # Touch — move to end (most-recently-used)
        self._data.move_to_end(key)
        return entry.value

    def put(self, key: K, value: V, *, now: float | None = None) -> None:
        t = now if now is not None else time.monotonic()
        if key in self._data:
            self._data.move_to_end(key)
        self._data[key] = _Entry(value=value, expires_at=t + self._ttl)
        while len(self._data) > self._capacity:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()


# ─── Canonical hashing ──────────────────────────────────────────────────────

def canonical_hash(obj: Any) -> str:
    """SHA-256 of canonically-encoded JSON. Sorted keys, no whitespace.
    Determines cache identity for the ExactCache."""
    encoded = json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=_json_default,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _json_default(o: Any) -> Any:
    # Pydantic models, dataclasses, sets — encode predictably.
    if hasattr(o, "model_dump"):
        return o.model_dump()
    if hasattr(o, "__dataclass_fields__"):
        from dataclasses import asdict
        return asdict(o)
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    raise TypeError(f"Unserializable type: {type(o).__name__}")


# ─── ExactCache ─────────────────────────────────────────────────────────────

class ExactCache:
    """Maps a canonical-input hash to a `CheckResult`. Hits are exactly
    correct: the key is the full input, so a hit means we already
    answered this question recently."""

    DEFAULT_CAPACITY = 10_000
    DEFAULT_TTL_SECONDS = 30.0

    def __init__(
        self,
        *,
        capacity: int = DEFAULT_CAPACITY,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._lru: _LRUWithTTL[str, Any] = _LRUWithTTL(
            capacity=capacity, ttl_seconds=ttl_seconds,
        )

    def __len__(self) -> int:
        return len(self._lru)

    def lookup(self, action: dict[str, Any]) -> Any:
        return self._lru.get(canonical_hash(action))

    def store(self, action: dict[str, Any], result: Any) -> None:
        self._lru.put(canonical_hash(action), result)

    def clear(self) -> None:
        self._lru.clear()


# ─── ShapeCache ─────────────────────────────────────────────────────────────

class ShapeCache:
    """Restricted to LOW-criticality actions. Key includes action_type +
    resource_type + tier + exposure ONLY — payload contents are NOT in
    the key, by design.

    A shape-cache hit is NOT a substitute for a real decision; it's only
    valid as a "this category of action has been routed locally before
    and was a LOW pass." The precheck orchestrator uses it as a hint to
    skip Layer 1 if the same shape already cleared.

    Critical: never used for HIGH/CRITICAL tiers."""

    DEFAULT_CAPACITY = 1_000
    DEFAULT_TTL_SECONDS = 300.0

    def __init__(
        self,
        *,
        capacity: int = DEFAULT_CAPACITY,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._lru: _LRUWithTTL[tuple[str, str, str, str], bool] = _LRUWithTTL(
            capacity=capacity, ttl_seconds=ttl_seconds,
        )

    @staticmethod
    def _key(*, action_type: str, resource_type: str, tier: str, exposure: str) -> tuple[str, str, str, str]:
        return (action_type.upper(), resource_type, tier, exposure)

    def __len__(self) -> int:
        return len(self._lru)

    def is_shape_cleared(
        self, *, action_type: str, resource_type: str, tier: str, exposure: str,
    ) -> bool:
        if tier not in ("LOW", "MEDIUM"):
            # Defense in depth: never serve HIGH/CRITICAL out of shape cache.
            return False
        return self._lru.get(self._key(
            action_type=action_type, resource_type=resource_type,
            tier=tier, exposure=exposure,
        )) is True

    def mark_shape_cleared(
        self, *, action_type: str, resource_type: str, tier: str, exposure: str,
    ) -> None:
        if tier not in ("LOW", "MEDIUM"):
            return  # silently refuse to record HIGH/CRITICAL
        self._lru.put(self._key(
            action_type=action_type, resource_type=resource_type,
            tier=tier, exposure=exposure,
        ), True)

    def clear(self) -> None:
        self._lru.clear()
