"""Shared pytest fixtures for the Rhetra SDK test suite."""

from __future__ import annotations

import os
from typing import Any

import httpx
import pytest


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wipe RHETRA_* env vars per test so leaked state can't affect a run."""
    for k in list(os.environ.keys()):
        if k.startswith("RHETRA_"):
            monkeypatch.delenv(k, raising=False)


def make_mock_transport(
    handler: Any,
) -> httpx.MockTransport:
    """Wrap a synchronous handler `(httpx.Request) -> httpx.Response` in a
    MockTransport. Tests call this to inject canned gateway responses
    without spinning a server."""
    return httpx.MockTransport(handler)


VALID_KEY = "rhetra_org_live_" + "A" * 32
VALID_AGT_KEY = "rhetra_agt_live_" + "B" * 32


def stamp_v2(payload: dict[str, Any]) -> dict[str, Any]:
    """Ensure the SDK-required wire contract version stamps are present
    on a test response payload. Phase 14.2 / Slice A added strict
    api_version validation; pre-14.2 test fixtures didn't carry the
    stamp. Caller-supplied keys override the defaults so tests that
    need to exercise version-mismatch behavior still can."""
    return {"api_version": "v2", "schema_version": "2026-05-01", **payload}
