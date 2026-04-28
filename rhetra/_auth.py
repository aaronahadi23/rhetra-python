"""Opaque API key handling for the Rhetra SDK.

Mirrors the format invariants enforced by the engine's lib/v1-auth.ts and
the Cloudflare Worker — keep them in lockstep. A key looks like:

    rhetra_<scope>_<env>_<32 url-safe base64 chars>

  scope ∈ {"org", "agt"}
  env   ∈ {"live", "test"}

The SDK does not need to *mint* keys (provisioning is a server-side
concern); it only validates the format before issuing the network call.
That keeps malformed keys from hitting the gateway and burning a 401.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

KEY_FORMAT: Final = re.compile(
    r"^rhetra_(org|agt)_(live|test)_([A-Za-z0-9_\-]{32})$"
)


@dataclass(frozen=True)
class ParsedKey:
    """Validated components of an opaque API key."""

    scope: str
    env: str
    random: str


class InvalidKeyFormatError(ValueError):
    """Raised when a key doesn't match the documented format."""


def parse_key(raw: str | None) -> ParsedKey | None:
    """Validate the wire format. Returns ParsedKey on success, None otherwise.

    Does NOT verify the key against the gateway (that's a network call).
    Use :func:`require_valid_key` when you want to fail loudly at client
    construction time instead of letting the first API call return 401.
    """
    if not isinstance(raw, str):
        return None
    m = KEY_FORMAT.match(raw)
    if not m:
        return None
    return ParsedKey(scope=m.group(1), env=m.group(2), random=m.group(3))


def is_valid_key_format(raw: str) -> bool:
    return parse_key(raw) is not None


def require_valid_key(raw: str | None) -> ParsedKey:
    """Validate the format and raise :class:`InvalidKeyFormatError` if the
    key is malformed. Used inside Client.__init__ so misuse fails loudly
    at construction time instead of on the first API call."""
    if raw is None or not raw.strip():
        raise InvalidKeyFormatError(
            "api_key is required (or set RHETRA_API_KEY in the environment)"
        )
    parsed = parse_key(raw)
    if parsed is None:
        raise InvalidKeyFormatError(
            "Invalid API key format. Expected: "
            "rhetra_(org|agt)_(live|test)_<32 url-safe base64 chars>"
        )
    return parsed
