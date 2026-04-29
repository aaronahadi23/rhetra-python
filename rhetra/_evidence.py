"""LocalReceipt batcher with disk-backed retry queue.

Every LOCAL_PASS that the runtime resolves produces a LocalReceipt. The
batcher buffers them in memory, flushes when the buffer reaches
batch_size or after max_age_seconds, and POSTs to /api/v2/receipts/batch.

If the upload fails, the batcher persists the queue to
~/.rhetra/pending-receipts/ and retries on the next flush. Local
receipts are never silently dropped — the disk-backed queue is the
durability boundary for the local tier.

For the 0.1.0a1 release the batcher is a synchronous, blocking write on
flush; the async client wraps it in a thread executor to avoid blocking
the event loop.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Callable

from .types import CriticalityTier, LocalReceipt


PENDING_DIR_DEFAULT = Path.home() / ".rhetra" / "pending-receipts"


def _now_iso() -> str:
    """ISO-8601 UTC with millisecond precision (gateway's expected shape)."""
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def make_local_receipt(
    *,
    actor_id: str,
    action_type: str,
    resource_type: str | None,
    criticality_tier: CriticalityTier,
    sdk_version: str,
    action_input_hash: str,
    policy_bundle_version: str = "snap_pending_phase_15",
    occurred_at: str | None = None,
) -> LocalReceipt:
    """Build a LocalReceipt with a fresh client_local_receipt_id."""
    return LocalReceipt(
        client_local_receipt_id="lrcpt_" + uuid.uuid4().hex,
        actor_id=actor_id,
        action_type=action_type,
        resource_type=resource_type,
        criticality_tier=criticality_tier,
        policy_bundle_version=policy_bundle_version,
        sdk_version=sdk_version,
        action_input_hash=action_input_hash,
        occurred_at=occurred_at or _now_iso(),
    )


# ─── Batcher ────────────────────────────────────────────────────────────────

UploadFn = Callable[[list[dict[str, Any]]], None]


@dataclass
class BatcherStats:
    enqueued: int = 0
    uploaded: int = 0
    persisted_to_disk: int = 0
    upload_errors: int = 0


class LocalReceiptBatcher:
    """Thread-safe in-memory buffer + disk-backed retry queue.

    Caller supplies the `upload` callable — usually a closure around the
    Client's HTTP POST to /api/v2/receipts/batch. The batcher is unaware of
    HTTP details so the disk queue is exercisable in tests.
    """

    DEFAULT_BATCH_SIZE = 50
    DEFAULT_MAX_AGE_SECONDS = 30.0

    def __init__(
        self,
        *,
        upload: UploadFn,
        batch_size: int = DEFAULT_BATCH_SIZE,
        max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS,
        pending_dir: Path | None = None,
    ) -> None:
        self._upload = upload
        self._batch_size = batch_size
        self._max_age_seconds = max_age_seconds
        self._pending_dir = pending_dir or PENDING_DIR_DEFAULT
        self._buffer: list[LocalReceipt] = []
        self._buffer_started_at: float | None = None
        self._lock = Lock()
        self.stats = BatcherStats()

    # ─── Public API ────────────────────────────────────────────────────

    def record(self, receipt: LocalReceipt) -> None:
        """Append a receipt; flush if full / stale."""
        with self._lock:
            if not self._buffer:
                self._buffer_started_at = time.monotonic()
            self._buffer.append(receipt)
            self.stats.enqueued += 1

            full = len(self._buffer) >= self._batch_size
            stale = (
                self._buffer_started_at is not None
                and time.monotonic() - self._buffer_started_at >= self._max_age_seconds
            )

        if full or stale:
            self.flush()

    def flush(self) -> None:
        """Drain in-memory buffer + any disk-pending receipts and POST.
        On failure, persists the entire batch to disk for next-flush retry.
        Never raises — flush errors are observable through `stats`."""
        with self._lock:
            in_memory = self._buffer
            self._buffer = []
            self._buffer_started_at = None

        # Pull any pending disk-resident receipts so they retry
        # alongside fresh ones.
        on_disk = self._drain_disk()
        all_receipts = on_disk + in_memory
        if not all_receipts:
            return

        payload = [r.model_dump() for r in all_receipts]
        try:
            self._upload(payload)
            self.stats.uploaded += len(all_receipts)
        except Exception:
            self.stats.upload_errors += 1
            self._persist_to_disk(all_receipts)

    def pending_disk_count(self) -> int:
        if not self._pending_dir.exists():
            return 0
        return sum(1 for p in self._pending_dir.glob("*.json") if p.is_file())

    # ─── Disk-backed queue ─────────────────────────────────────────────

    def _persist_to_disk(self, receipts: list[LocalReceipt]) -> None:
        self._pending_dir.mkdir(parents=True, exist_ok=True)
        for r in receipts:
            path = self._pending_dir / (r.client_local_receipt_id + ".json")
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(r.model_dump(), f, separators=(",", ":"), ensure_ascii=False)
                self.stats.persisted_to_disk += 1
            except OSError:
                # Even disk write fails — at this point we've stats-tracked
                # the error. Caller can react via `stats.upload_errors`.
                self.stats.upload_errors += 1

    def _drain_disk(self) -> list[LocalReceipt]:
        if not self._pending_dir.exists():
            return []
        out: list[LocalReceipt] = []
        for path in sorted(self._pending_dir.glob("*.json")):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                out.append(LocalReceipt.model_validate(data))
                # Remove only AFTER successful parse; if parse fails we
                # leave the file for manual triage.
                try:
                    os.unlink(path)
                except OSError:
                    pass
            except (OSError, json.JSONDecodeError, ValueError):
                # Corrupt receipt file — leave on disk for triage.
                continue
        return out
