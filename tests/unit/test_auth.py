"""Tests for the opaque-API-key format helpers."""

from __future__ import annotations

import pytest

from rhetra._auth import (
    InvalidKeyFormatError,
    is_valid_key_format,
    parse_key,
    require_valid_key,
)


class TestParseKey:
    def test_parses_org_live(self) -> None:
        k = "rhetra_org_live_" + "A" * 32
        p = parse_key(k)
        assert p is not None
        assert p.scope == "org"
        assert p.env == "live"
        assert p.random == "A" * 32

    def test_parses_agt_test(self) -> None:
        k = "rhetra_agt_test_" + "B" * 32
        p = parse_key(k)
        assert p is not None
        assert p.scope == "agt"
        assert p.env == "test"

    def test_accepts_url_safe_base64_chars(self) -> None:
        # 32 chars including hyphen + underscore (URL-safe base64 alphabet)
        random = "AaBb-_-_-_-_-_-_-_-_-_-_-_-_-_12"
        assert len(random) == 32
        assert parse_key("rhetra_org_live_" + random) is not None

    def test_rejects_wrong_prefix(self) -> None:
        assert parse_key("rht_org_live_" + "A" * 32) is None

    def test_rejects_unknown_scope(self) -> None:
        assert parse_key("rhetra_admin_live_" + "A" * 32) is None

    def test_rejects_unknown_env(self) -> None:
        assert parse_key("rhetra_org_prod_" + "A" * 32) is None

    def test_rejects_short_random(self) -> None:
        assert parse_key("rhetra_org_live_" + "A" * 31) is None

    def test_rejects_long_random(self) -> None:
        assert parse_key("rhetra_org_live_" + "A" * 33) is None

    def test_rejects_non_url_safe_chars(self) -> None:
        # '+' and '/' are NOT URL-safe — should be rejected.
        assert parse_key("rhetra_org_live_" + "+" + "A" * 31) is None
        assert parse_key("rhetra_org_live_" + "/" + "A" * 31) is None

    def test_rejects_non_string(self) -> None:
        assert parse_key(None) is None
        assert parse_key(123) is None  # type: ignore[arg-type]


class TestIsValidKeyFormat:
    def test_returns_bool(self) -> None:
        assert is_valid_key_format("rhetra_org_live_" + "A" * 32) is True
        assert is_valid_key_format("not-a-key") is False


class TestRequireValidKey:
    def test_returns_parsed_key_on_success(self) -> None:
        p = require_valid_key("rhetra_org_live_" + "A" * 32)
        assert p.scope == "org"

    def test_raises_on_none(self) -> None:
        with pytest.raises(InvalidKeyFormatError, match="required"):
            require_valid_key(None)

    def test_raises_on_empty(self) -> None:
        with pytest.raises(InvalidKeyFormatError):
            require_valid_key("")

    def test_raises_on_whitespace(self) -> None:
        with pytest.raises(InvalidKeyFormatError):
            require_valid_key("   ")

    def test_raises_on_malformed(self) -> None:
        with pytest.raises(InvalidKeyFormatError, match="format"):
            require_valid_key("not-a-rhetra-key")
