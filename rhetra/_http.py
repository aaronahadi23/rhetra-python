"""HTTP transport for the Rhetra SDK.

Wraps httpx with:
  • Authorization header injection
  • Connect/retry behavior — exponential backoff with jitter on 5xx,
    429 (rate limit), 408 (request timeout), and network errors. The
    Retry-After header is honored when the engine sets it. 4xx other
    than 429/408 is programmer-fixable, not retry-fixable.
  • Status code → exception translation
  • Timeout enforcement (default 5s connect, 30s read; configurable)
"""

from __future__ import annotations

import random
import time
from typing import Any

import httpx

from .exceptions import (
    DurableEvidenceWriteError,
    InvalidApiKeyError,
    RhetraUnavailableError,
)


# ─── Retry tuning ───────────────────────────────────────────────────────────
# Audit Fix 11 (2026-05-07) — exponential backoff with jitter,
# capped to keep the worst-case retry budget bounded.

RETRY_BASE_S = 0.25      # initial sleep before retry attempt 1
RETRY_MAX_S = 8.0        # cap per-retry sleep so a single 429 storm can't
                         # block the caller for minutes
RETRY_MAX_RETRY_AFTER_S = 30.0  # cap server-supplied Retry-After


def _parse_retry_after(value: str | None) -> float | None:
    """Parse a Retry-After header value. Returns seconds or None.

    Supports the integer-seconds form (RFC 7231 §7.1.3 most common
    case). HTTP-date form is rare for rate-limit responses and is
    intentionally ignored here — the caller's exponential backoff
    handles the case where the header isn't parseable.
    """
    if not value:
        return None
    try:
        secs = float(value)
    except ValueError:
        return None
    if secs <= 0:
        return None
    return min(secs, RETRY_MAX_RETRY_AFTER_S)


def _backoff_seconds(attempt: int, retry_after: float | None) -> float:
    """Compute sleep before the next retry. Honors Retry-After when set;
    otherwise exponential 2^attempt with jitter, capped at RETRY_MAX_S."""
    if retry_after is not None:
        return retry_after
    base = min(RETRY_BASE_S * (2 ** attempt), RETRY_MAX_S)
    return base * (0.5 + random.random())  # jitter range [0.5, 1.5)*base

DEFAULT_TIMEOUT_S = 30.0
DEFAULT_CONNECT_TIMEOUT_S = 5.0
DEFAULT_RETRIES = 2


class HttpClient:
    """Synchronous HTTP wrapper. Owns an httpx.Client; close it explicitly
    or use the context-manager form on the public Client."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            headers={
                "authorization": f"Bearer {api_key}",
                "user-agent": user_agent,
                "content-type": "application/json",
                "accept": "application/json",
            },
            transport=transport,
        )
        self._retries = max(0, retries)

    def post(
        self,
        path: str,
        json: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> httpx.Response:
        return self._request("POST", path, idempotency_key=idempotency_key, json=json)

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        return self._request("GET", path, params=params)

    def _request(
        self,
        method: str,
        path: str,
        *,
        idempotency_key: str | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        # Phase 14.2 / Slice A — same idempotency key flows through every
        # retry. The engine deduplicates on (orgId, key) within a 5-minute
        # window, so a flaky network producing N retries still writes
        # exactly one DecisionLog row.
        per_request_headers = dict(kwargs.pop("headers", {}) or {})
        if idempotency_key is not None:
            per_request_headers["x-rhetra-idempotency-key"] = idempotency_key

        last_err: BaseException | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = self._client.request(
                    method, path, headers=per_request_headers, **kwargs,
                )
            except httpx.RequestError as e:
                last_err = e
                if attempt >= self._retries:
                    raise RhetraUnavailableError(
                        f"Rhetra gateway unreachable: {e!s}", cause=e
                    ) from e
                # Network errors get exponential backoff, no Retry-After.
                time.sleep(_backoff_seconds(attempt, None))
                continue

            # Audit Fix 11 (2026-05-07) — retry on 5xx, 429, 408. Honor
            # Retry-After when the engine sets it (rate limiter does;
            # 5xx usually doesn't).
            retryable = resp.status_code >= 500 or resp.status_code in (429, 408)
            if retryable:
                last_err = httpx.HTTPStatusError(
                    f"server returned {resp.status_code}",
                    request=resp.request, response=resp,
                )
                if attempt >= self._retries:
                    if resp.status_code == 503:
                        try:
                            body = resp.json()
                        except Exception:
                            body = {}
                        if isinstance(body, dict) and "Durable evidence" in (body.get("error") or ""):
                            raise DurableEvidenceWriteError(
                                body.get("error") or "Gateway 503", cause=last_err
                            )
                    raise RhetraUnavailableError(
                        f"Rhetra gateway returned {resp.status_code}",
                        cause=last_err,
                    )
                retry_after = _parse_retry_after(resp.headers.get("retry-after"))
                time.sleep(_backoff_seconds(attempt, retry_after))
                continue

            if resp.status_code == 401:
                raise InvalidApiKeyError(
                    "Rhetra gateway rejected the API key. "
                    "Verify the key is correct, not revoked, "
                    "and that 'live' vs 'test' matches your environment."
                )

            return resp

        # Unreachable — the loop either returns or raises.
        raise RhetraUnavailableError(
            "Rhetra gateway unreachable (exhausted retries)",
            cause=last_err,
        )

    def close(self) -> None:
        self._client.close()


class AsyncHttpClient:
    """Async counterpart. Owns an httpx.AsyncClient."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S,
        retries: int = DEFAULT_RETRIES,
        user_agent: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_s, connect=connect_timeout_s),
            headers={
                "authorization": f"Bearer {api_key}",
                "user-agent": user_agent,
                "content-type": "application/json",
                "accept": "application/json",
            },
            transport=transport,
        )
        self._retries = max(0, retries)

    async def post(
        self,
        path: str,
        json: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> httpx.Response:
        return await self._request("POST", path, idempotency_key=idempotency_key, json=json)

    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        return await self._request("GET", path, params=params)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        idempotency_key: str | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        # Phase 14.2 / Slice A — same idempotency key flows through every
        # retry; engine dedups on (orgId, key) within 5 minutes.
        per_request_headers = dict(kwargs.pop("headers", {}) or {})
        if idempotency_key is not None:
            per_request_headers["x-rhetra-idempotency-key"] = idempotency_key

        import asyncio

        last_err: BaseException | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = await self._client.request(
                    method, path, headers=per_request_headers, **kwargs,
                )
            except httpx.RequestError as e:
                last_err = e
                if attempt >= self._retries:
                    raise RhetraUnavailableError(
                        f"Rhetra gateway unreachable: {e!s}", cause=e
                    ) from e
                await asyncio.sleep(_backoff_seconds(attempt, None))
                continue

            # Audit Fix 11 (2026-05-07) — retry on 5xx, 429, 408.
            retryable = resp.status_code >= 500 or resp.status_code in (429, 408)
            if retryable:
                last_err = httpx.HTTPStatusError(
                    f"server returned {resp.status_code}",
                    request=resp.request, response=resp,
                )
                if attempt >= self._retries:
                    if resp.status_code == 503:
                        try:
                            body = resp.json()
                        except Exception:
                            body = {}
                        if isinstance(body, dict) and "Durable evidence" in (body.get("error") or ""):
                            raise DurableEvidenceWriteError(
                                body.get("error") or "Gateway 503", cause=last_err
                            )
                    raise RhetraUnavailableError(
                        f"Rhetra gateway returned {resp.status_code}",
                        cause=last_err,
                    )
                retry_after = _parse_retry_after(resp.headers.get("retry-after"))
                await asyncio.sleep(_backoff_seconds(attempt, retry_after))
                continue

            if resp.status_code == 401:
                raise InvalidApiKeyError(
                    "Rhetra gateway rejected the API key."
                )

            return resp

        raise RhetraUnavailableError(
            "Rhetra gateway unreachable (exhausted retries)",
            cause=last_err,
        )

    async def aclose(self) -> None:
        await self._client.aclose()
