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
