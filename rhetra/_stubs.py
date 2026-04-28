"""Stub entry points for console scripts that ship in later alphas.

`rhetra-mcp` lands in 0.1.0a3 (Subtask F). We register the entry-point
name now so users who eagerly install 0.1.0a1 don't need to upgrade
the install metadata when 0.1.0a3 hits — they just upgrade the wheel.
"""

from __future__ import annotations

import sys


def rhetra_mcp_main() -> int:
    print(
        "rhetra-mcp ships in rhetra 0.1.0a3 (Phase 14 Subtask F).\n"
        "Upgrade the package when the alpha is published:\n"
        "  pip install --upgrade --pre rhetra",
        file=sys.stderr,
    )
    return 2
