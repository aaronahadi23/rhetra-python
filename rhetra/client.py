"""Client + AsyncClient — the public API of the Rhetra SDK.

0.1.0a1 ships the remote-only path: every check round-trips to the hosted
gateway (POST /v1/check). 0.1.0a2 wires the two-tier runtime (local pass
for LOW-criticality, remote check for material/CRITICAL); the public API
shape stays the same — only the `routing` field on CheckResult changes.
"""

from __future__ import annotations

import contextlib
import functools
import os
from typing import Any, Awaitable, Callable, TypeVar

from . import __version__
from ._auth import require_valid_key
from ._http import AsyncHttpClient, HttpClient
from .exceptions import RhetraConfigError, RhetraUnavailableError
from .types import (
    ActionType,
    CheckRequest,
    CheckResult,
    UnavailablePolicy,
)

DEFAULT_BASE_URL = "https://api.rhetra.io"
DEFAULT_USER_AGENT = f"rhetra-python/{__version__}"

F = TypeVar("F", bound=Callable[..., Any])


# ─── Shared validation ──────────────────────────────────────────────────────

def _validate_unavailable_policy(policy: UnavailablePolicy) -> UnavailablePolicy:
    if policy == "allow_dev_only" and os.environ.get("RHETRA_ENV") == "production":
        raise RhetraConfigError(
            "unavailable_policy='allow_dev_only' is forbidden when "
            "RHETRA_ENV=production. Use 'raise' or 'block' in production."
        )
    return policy


def _build_request_body(req: CheckRequest) -> dict[str, Any]:
    """Pydantic v2 emits the wire shape directly from model_dump."""
    return req.model_dump(exclude_none=True, by_alias=False)


def _parse_response(payload: dict[str, Any], routing: str = "REMOTE_CHECK") -> CheckResult:
    payload = dict(payload)  # don't mutate caller's dict
    payload.setdefault("routing", routing)
    return CheckResult.model_validate(payload)


# ─── Client (sync) ──────────────────────────────────────────────────────────

class Client:
    """Synchronous Rhetra SDK client.

    Usage::

        client = rhetra.Client(api_key="rhetra_org_live_xxxxxx")
        result = client.check(
            actor_id="agent-1",
            action_type="READ",
            resource_type="PATIENT_RECORD",
            jurisdiction="US-CO",
            domains=["HEALTHCARE"],
        )
        result.enforce()

    Or as a context manager (recommended)::

        with rhetra.Client(api_key="...") as client:
            client.check(...).enforce()
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        unavailable_policy: UnavailablePolicy = "raise",
        timeout_s: float = 30.0,
        connect_timeout_s: float = 5.0,
        retries: int = 2,
        user_agent: str | None = None,
        _http: HttpClient | None = None,
    ) -> None:
        api_key = api_key or os.environ.get("RHETRA_API_KEY")
        require_valid_key(api_key)
        assert api_key is not None  # narrowed by require_valid_key

        self.unavailable_policy = _validate_unavailable_policy(unavailable_policy)

        if unavailable_policy == "allow_dev_only":
            import warnings
            warnings.warn(
                "Rhetra Client constructed with unavailable_policy='allow_dev_only'. "
                "Network failures will return synthetic ALLOW with a warning. "
                "Never use in production.",
                stacklevel=2,
            )

        self._http = _http or HttpClient(
            base_url=base_url,
            api_key=api_key,
            timeout_s=timeout_s,
            connect_timeout_s=connect_timeout_s,
            retries=retries,
            user_agent=user_agent or DEFAULT_USER_AGENT,
        )
        self._closed = False

    # ─── Core check ─────────────────────────────────────────────────────

    def check(
        self,
        *,
        actor_id: str,
        action_type: ActionType,
        resource_type: str,
        resource_id: str | None = None,
        natural_language_action: str | None = None,
        jurisdiction: str | list[str],
        domains: list[str],
        context: dict[str, Any] | None = None,
        organization_id: str | None = None,
        workflow_id: str | None = None,
        client_local_receipt_id: str | None = None,
    ) -> CheckResult:
        """Run a check against the hosted gateway and return the result.

        Returns a :class:`CheckResult`. Use :meth:`CheckResult.enforce` to
        convert non-actionable outcomes to exceptions.
        """
        req = CheckRequest(
            actor_id=actor_id,
            action_type=action_type,
            resource_type=resource_type,
            resource_id=resource_id,
            natural_language_action=natural_language_action,
            jurisdiction=jurisdiction,
            domains=domains,
            context=context or {},
            organization_id=organization_id,
            workflow_id=workflow_id,
            client_local_receipt_id=client_local_receipt_id,
        )
        return self._send(req)

    def _send(self, req: CheckRequest) -> CheckResult:
        if self._closed:
            raise RhetraConfigError("Client.close() has already been called")
        try:
            resp = self._http.post("/v1/check", json=_build_request_body(req))
        except RhetraUnavailableError:
            if self.unavailable_policy == "raise":
                raise
            if self.unavailable_policy == "block":
                return CheckResult(
                    outcome="BLOCK",
                    routing="REMOTE_CHECK",
                    reason="Rhetra gateway unreachable; failing closed by policy",
                )
            # allow_dev_only — synthesize an ALLOW with a warning. Never
            # used in production (constructor refuses).
            import warnings
            warnings.warn(
                "Rhetra unavailable; allow_dev_only policy emitting synthetic ALLOW",
                stacklevel=3,
            )
            return CheckResult(
                outcome="ALLOW",
                routing="REMOTE_CHECK",
                reason="synthetic ALLOW (allow_dev_only policy; network unavailable)",
            )

        return _parse_response(resp.json())

    # ─── Imperative helpers (per doc §5.3) ──────────────────────────────

    @contextlib.contextmanager
    def guard_action(
        self, **check_kwargs: Any,
    ):
        """Context manager: raises before the wrapped block runs if the
        outcome is not ALLOW or MODIFY."""
        result = self.check(**check_kwargs)
        result.enforce()
        yield result

    def guard(self, **default_kwargs: Any) -> Callable[[F], F]:
        """Decorator factory: wraps a function with a check. The wrapped
        function MUST accept actor_id; the check is run before the body
        executes.

        Example::

            @client.guard(domains=["HEALTHCARE"], jurisdiction="US-CO")
            def fetch_patient(patient_id: str, *, actor_id: str):
                return db.fetch(patient_id)
        """

        def decorator(func: F) -> F:  # type: ignore[type-var]
            @functools.wraps(func)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                actor_id = kwargs.get("actor_id")
                if not actor_id:
                    raise RhetraConfigError(
                        "guard()-decorated functions must be called with actor_id="
                    )
                merged = {
                    "actor_id": actor_id,
                    "action_type": default_kwargs.get("action_type", "READ"),
                    "resource_type": default_kwargs.get("resource_type", func.__name__),
                    **{k: v for k, v in default_kwargs.items()
                       if k not in ("actor_id", "action_type", "resource_type")},
                }
                self.check(**merged).enforce()
                return func(*args, **kwargs)
            return wrapper  # type: ignore[return-value]

        return decorator

    # ─── Lifecycle ──────────────────────────────────────────────────────

    def close(self) -> None:
        if self._closed:
            return
        self._http.close()
        self._closed = True

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


# ─── AsyncClient ────────────────────────────────────────────────────────────

class AsyncClient:
    """Asynchronous Rhetra SDK client.

    Construction mirrors :class:`Client`. Use::

        async with rhetra.AsyncClient(api_key="...") as client:
            result = await client.check(...)
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        unavailable_policy: UnavailablePolicy = "raise",
        timeout_s: float = 30.0,
        connect_timeout_s: float = 5.0,
        retries: int = 2,
        user_agent: str | None = None,
        _http: AsyncHttpClient | None = None,
    ) -> None:
        api_key = api_key or os.environ.get("RHETRA_API_KEY")
        require_valid_key(api_key)
        assert api_key is not None

        self.unavailable_policy = _validate_unavailable_policy(unavailable_policy)
        if unavailable_policy == "allow_dev_only":
            import warnings
            warnings.warn(
                "Rhetra AsyncClient constructed with unavailable_policy='allow_dev_only'. "
                "Never use in production.",
                stacklevel=2,
            )

        self._http = _http or AsyncHttpClient(
            base_url=base_url,
            api_key=api_key,
            timeout_s=timeout_s,
            connect_timeout_s=connect_timeout_s,
            retries=retries,
            user_agent=user_agent or DEFAULT_USER_AGENT,
        )
        self._closed = False

    async def check(
        self,
        *,
        actor_id: str,
        action_type: ActionType,
        resource_type: str,
        resource_id: str | None = None,
        natural_language_action: str | None = None,
        jurisdiction: str | list[str],
        domains: list[str],
        context: dict[str, Any] | None = None,
        organization_id: str | None = None,
        workflow_id: str | None = None,
        client_local_receipt_id: str | None = None,
    ) -> CheckResult:
        req = CheckRequest(
            actor_id=actor_id,
            action_type=action_type,
            resource_type=resource_type,
            resource_id=resource_id,
            natural_language_action=natural_language_action,
            jurisdiction=jurisdiction,
            domains=domains,
            context=context or {},
            organization_id=organization_id,
            workflow_id=workflow_id,
            client_local_receipt_id=client_local_receipt_id,
        )
        return await self._send(req)

    async def _send(self, req: CheckRequest) -> CheckResult:
        if self._closed:
            raise RhetraConfigError("AsyncClient.aclose() has already been called")
        try:
            resp = await self._http.post("/v1/check", json=_build_request_body(req))
        except RhetraUnavailableError:
            if self.unavailable_policy == "raise":
                raise
            if self.unavailable_policy == "block":
                return CheckResult(
                    outcome="BLOCK", routing="REMOTE_CHECK",
                    reason="Rhetra gateway unreachable; failing closed by policy",
                )
            import warnings
            warnings.warn(
                "Rhetra unavailable; allow_dev_only policy emitting synthetic ALLOW",
                stacklevel=3,
            )
            return CheckResult(
                outcome="ALLOW", routing="REMOTE_CHECK",
                reason="synthetic ALLOW (allow_dev_only policy; network unavailable)",
            )

        return _parse_response(resp.json())

    async def aclose(self) -> None:
        if self._closed:
            return
        await self._http.aclose()
        self._closed = True

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()
