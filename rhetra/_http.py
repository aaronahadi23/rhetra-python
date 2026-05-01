"""HTTP transport for the Rhetra SDK.

Wraps httpx with:
  • Authorization header injection
  • Connect/retry behavior (linear retry, max 2 attempts on 5xx and network
    errors — never on 4xx; client errors are programmer-fixable, not retry-fixable)
  • Status code → exception translation
  • Timeout enforcement (default 5s connect, 10s read; configurable)

The two-tier runtime in Subtask E sits on top of this module — for now
the SDK is remote-only.
"""

from __future__ import annotations

from typing import Any

import httpx

from .exceptions import (
    DurableEvidenceWriteError,
    InvalidApiKeyError,
    RhetraUnavailableError,
)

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
                continue

            if resp.status_code >= 500:
                # 503 + the doc's evidence-write error → distinct exception
                # so callers can branch on retry strategy.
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
                continue

            if resp.status_code >= 500:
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
