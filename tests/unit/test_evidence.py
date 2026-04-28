"""Tests for LocalReceiptBatcher + disk-backed retry queue."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rhetra._evidence import LocalReceiptBatcher, make_local_receipt


def _fake_receipt(idx: int = 0):
    return make_local_receipt(
        actor_id="actor-" + str(idx),
        action_type="READ",
        resource_type="PATIENT_RECORD",
        criticality_tier="LOW",
        sdk_version="0.1.0a1",
        action_input_hash="ab" * 32,
    )


class TestBatcherFlushBehavior:
    def test_flush_at_batch_size(self) -> None:
        uploaded: list[list[dict]] = []
        b = LocalReceiptBatcher(
            upload=lambda payload: uploaded.append(payload),
            batch_size=3, max_age_seconds=60.0,
        )
        for i in range(3):
            b.record(_fake_receipt(i))
        assert len(uploaded) == 1
        assert len(uploaded[0]) == 3
        assert b.stats.uploaded == 3

    def test_explicit_flush_drains_partial_batch(self) -> None:
        uploaded: list[list[dict]] = []
        b = LocalReceiptBatcher(upload=lambda p: uploaded.append(p), batch_size=10)
        b.record(_fake_receipt(1))
        b.record(_fake_receipt(2))
        b.flush()
        assert len(uploaded) == 1
        assert len(uploaded[0]) == 2

    def test_flush_with_empty_buffer_is_noop(self) -> None:
        called = 0
        def upload(p):
            nonlocal called
            called += 1
        b = LocalReceiptBatcher(upload=upload)
        b.flush()
        assert called == 0


class TestDiskBackedQueue:
    def test_upload_failure_persists_to_disk(self, tmp_path: Path) -> None:
        def boom(payload):
            raise RuntimeError("network down")

        b = LocalReceiptBatcher(
            upload=boom, batch_size=2,
            pending_dir=tmp_path / "pending",
        )
        for i in range(2):
            b.record(_fake_receipt(i))
        assert b.stats.upload_errors >= 1
        assert b.pending_disk_count() == 2

    def test_disk_queue_drains_on_next_flush(self, tmp_path: Path) -> None:
        attempts: list[list[dict]] = []
        fail = True

        def maybe_fail(payload):
            attempts.append(payload)
            if fail:
                raise RuntimeError("still down")

        b = LocalReceiptBatcher(
            upload=maybe_fail, batch_size=2,
            pending_dir=tmp_path / "pending",
        )
        for i in range(2):
            b.record(_fake_receipt(i))
        # First flush failed → 2 receipts on disk
        assert b.pending_disk_count() == 2

        fail = False
        b.record(_fake_receipt(99))
        b.flush()  # 2 disk + 1 in-memory = 3 receipts in retry batch
        assert b.pending_disk_count() == 0
        # The retry batch should include the disk-resident pair PLUS the new one.
        last = attempts[-1]
        assert len(last) == 3

    def test_corrupt_disk_file_does_not_break_drain(self, tmp_path: Path) -> None:
        pending = tmp_path / "pending"
        pending.mkdir()
        (pending / "corrupt.json").write_text("not json", encoding="utf-8")

        uploaded: list[list[dict]] = []
        b = LocalReceiptBatcher(
            upload=lambda p: uploaded.append(p),
            batch_size=1, pending_dir=pending,
        )
        b.record(_fake_receipt(1))
        # Should not raise; corrupt file stays for triage.
        assert (pending / "corrupt.json").exists()
        # And the in-memory receipt did upload.
        assert len(uploaded) == 1


class TestReceiptShape:
    def test_make_local_receipt_has_required_fields(self) -> None:
        r = make_local_receipt(
            actor_id="agent-1",
            action_type="READ",
            resource_type="PATIENT_RECORD",
            criticality_tier="LOW",
            sdk_version="0.1.0a1",
            action_input_hash="ab" * 32,
        )
        assert r.client_local_receipt_id.startswith("lrcpt_")
        assert r.actor_id == "agent-1"
        assert r.criticality_tier == "LOW"
        assert r.policy_bundle_version  # not empty
        assert r.occurred_at.endswith("Z")

    def test_two_receipts_have_different_ids(self) -> None:
        a = make_local_receipt(
            actor_id="x", action_type="READ", resource_type="X",
            criticality_tier="LOW", sdk_version="0", action_input_hash="0",
        )
        b = make_local_receipt(
            actor_id="x", action_type="READ", resource_type="X",
            criticality_tier="LOW", sdk_version="0", action_input_hash="0",
        )
        assert a.client_local_receipt_id != b.client_local_receipt_id
