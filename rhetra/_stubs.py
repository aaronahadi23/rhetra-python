"""Console-script entry-point dispatcher.

`rhetra-mcp` is registered here so the import surface stays light when
users haven't installed the `mcp` extra. We try the real adapter first;
if `mcp` is not installed we print a clear remediation and exit 2.
"""

from __future__ import annotations

import sys


def rhetra_mcp_main() -> int:
    try:
        from .adapters.mcp import rhetra_mcp_main as _real_main
    except ImportError as e:
        print(
            "rhetra-mcp requires the `mcp` extra. Install with:\n"
            "  pip install --pre 'rhetra[mcp]'\n"
            f"Underlying import error: {e}",
            file=sys.stderr,
        )
        return 2
    return _real_main()
