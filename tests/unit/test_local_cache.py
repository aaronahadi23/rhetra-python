"""Tests for ExactCache + ShapeCache."""

from __future__ import annotations

import time

from rhetra.runtime.local_cache import ExactCache, ShapeCache, canonical_hash


class TestCanonicalHash:
    def test_deterministic_across_key_orders(self) -> None:
        a = canonical_hash({"a": 1, "b": [2, 3], "c": {"d": True}})
        b = canonical_hash({"c": {"d": True}, "b": [2, 3], "a": 1})
        assert a == b

    def test_different_for_different_values(self) -> None:
        a = canonical_hash({"x": 1})
        b = canonical_hash({"x": 2})
        assert a != b

    def test_handles_unicode(self) -> None:
        h = canonical_hash({"name": "café"})
        assert isinstance(h, str)
        assert len(h) == 64


class TestExactCache:
    def test_hit_returns_stored_value(self) -> None:
        c = ExactCache()
        c.store({"actor_id": "x", "action_type": "READ"}, "result-1")
        assert c.lookup({"actor_id": "x", "action_type": "READ"}) == "result-1"

    def test_miss_returns_none(self) -> None:
        c = ExactCache()
        assert c.lookup({"actor_id": "x"}) is None

    def test_ttl_expires_entry(self, monkeypatch) -> None:
        c = ExactCache(ttl_seconds=0.05)
        c.store({"a": 1}, "x")
        time.sleep(0.1)
        assert c.lookup({"a": 1}) is None

    def test_capacity_bounds_size(self) -> None:
        c = ExactCache(capacity=3)
        for i in range(10):
            c.store({"i": i}, i)
        assert len(c) == 3

    def test_evicts_least_recently_used(self) -> None:
        c = ExactCache(capacity=2)
        c.store({"a": 1}, "A")
        c.store({"a": 2}, "B")
        # Touch A to make it MRU
        assert c.lookup({"a": 1}) == "A"
        c.store({"a": 3}, "C")
        # B should have been evicted (LRU at the time of the third put)
        assert c.lookup({"a": 2}) is None
        assert c.lookup({"a": 1}) == "A"
        assert c.lookup({"a": 3}) == "C"

    def test_clear(self) -> None:
        c = ExactCache()
        c.store({"a": 1}, "x")
        c.clear()
        assert len(c) == 0


class TestShapeCache:
    def test_low_tier_shape_can_be_marked_and_read(self) -> None:
        s = ShapeCache()
        s.mark_shape_cleared(action_type="READ", resource_type="X", tier="LOW", exposure="INTERNAL")
        assert s.is_shape_cleared(action_type="READ", resource_type="X", tier="LOW", exposure="INTERNAL")

    def test_high_tier_refuses_to_mark(self) -> None:
        s = ShapeCache()
        s.mark_shape_cleared(action_type="TRANSMIT", resource_type="X", tier="HIGH", exposure="EXTERNAL_THIRD_PARTY")
        # Read-back must always return False for HIGH/CRITICAL.
        assert not s.is_shape_cleared(
            action_type="TRANSMIT", resource_type="X", tier="HIGH", exposure="EXTERNAL_THIRD_PARTY",
        )

    def test_critical_tier_refuses_to_mark(self) -> None:
        s = ShapeCache()
        s.mark_shape_cleared(action_type="DELETE", resource_type="X", tier="CRITICAL", exposure="INTERNAL")
        assert not s.is_shape_cleared(
            action_type="DELETE", resource_type="X", tier="CRITICAL", exposure="INTERNAL",
        )

    def test_action_type_normalized_to_upper(self) -> None:
        s = ShapeCache()
        s.mark_shape_cleared(action_type="read", resource_type="X", tier="LOW", exposure="INTERNAL")
        assert s.is_shape_cleared(action_type="READ", resource_type="X", tier="LOW", exposure="INTERNAL")

    def test_ttl_expires(self) -> None:
        s = ShapeCache(ttl_seconds=0.05)
        s.mark_shape_cleared(action_type="READ", resource_type="X", tier="LOW", exposure="INTERNAL")
        time.sleep(0.1)
        assert not s.is_shape_cleared(action_type="READ", resource_type="X", tier="LOW", exposure="INTERNAL")
