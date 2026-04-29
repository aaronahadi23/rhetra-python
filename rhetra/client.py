"""Client + AsyncClient — the public API of the Rhetra SDK.

0.1.0a1 ships the remote-only path: every check round-trips to the hosted
gateway (POST /api/v2/check). 0.1.0a2 wires the two-tier runtime (local pass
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
from ._evidence import LocalReceiptBatcher, make_local_receipt
from ._http import AsyncHttpClient, HttpClient
from .exceptions import RhetraConfigError, RhetraUnavailableError
from .runtime import Precheck, PrecheckResult
from .runtime.local_cache import canonical_hash
from .types import (
    ActionType,
    CheckRequest,
    CheckResult,
    Finding,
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


def _maybe_finalize_local(
    pre: PrecheckResult,
    args: dict[str, Any],
    batcher: LocalReceiptBatcher,
    local_only: bool,
) -> CheckResult | None:
    """Convert a precheck verdict to a CheckResult when the runtime
    decided NOT to round-trip. Returns None when REMOTE_CHECK is needed,
    in which case the caller proceeds with the network call.

    For LOCAL_PASS we mint a LocalReceipt and enqueue it on the batcher
    so it eventually batch-uploads to /api/v2/receipts/batch. The receipt id
    is returned in `local_receipt_id` for tracing.
    """
    from .runtime.classifier import classify_tier
    if pre.routing == "REMOTE_CHECK":
        return None

    tier = classify_tier(pre.criticality)

    if pre.routing == "LOCAL_HARD_STOP":
        # No network call. Use the worst finding as the public reason.
        worst = next(
            (f for f in pre.findings if f.recommended_gate_action == "HARD_STOP"),
            pre.findings[0] if pre.findings else None,
        )
        return CheckResult(
            outcome="NEEDS_HUMAN_REVIEW",
            routing="LOCAL_HARD_STOP",
            tier=tier,
            findings=[Finding(
                code=f.code, severity=f.severity, message=f.message,
                field_path=f.field_path, sample_redacted=f.sample_redacted,
                recommended_gate_action=f.recommended_gate_action,
            ) for f in pre.findings],
            reason=worst.message if worst else "Local CI hard stop",
        )

    # LOCAL_PASS — emit local receipt + return ALLOW.
    receipt = make_local_receipt(
        actor_id=str(args.get("actor_id") or ""),
        action_type=str(args.get("action_type") or ""),
        resource_type=str(args.get("resource_type") or "") or None,
        criticality_tier=tier,
        sdk_version=__version__,
        action_input_hash=canonical_hash(args),
    )
    if not local_only:
        batcher.record(receipt)

    return CheckResult(
        outcome="ALLOW",
        routing="LOCAL_PASS",
        tier=tier,
        local_receipt_id=receipt.client_local_receipt_id,
        from_cache=pre.from_cache,
        findings=[Finding(
            code=f.code, severity=f.severity, message=f.message,
            field_path=f.field_path, sample_redacted=f.sample_redacted,
            recommended_gate_action=f.recommended_gate_action,
        ) for f in pre.findings],
    )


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
        precheck: Precheck | None = None,
        local_only: bool = False,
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

        # Two-tier runtime — owns the per-process exact + shape caches.
        # local_only is a test-only escape hatch; production code paths
        # always allow remote routing.
        self._precheck = precheck or Precheck()
        self._local_only = local_only

        # Local receipts batch-upload to /api/v2/receipts/batch. The batcher
        # is unaware of HTTP details; we close the loop here.
        def _upload(payload: list[dict[str, Any]]) -> None:
            if local_only:
                return  # tests
            self._http.post("/api/v2/receipts/batch", json={"receipts": payload})

        self._batcher = LocalReceiptBatcher(upload=_upload)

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

        # ─── Two-tier runtime: try to resolve locally first ─────────────
        args = req.model_dump(exclude_none=True)
        local = self._precheck.evaluate(args)
        local_decision = _maybe_finalize_local(local, args, self._batcher, self._local_only)
        if local_decision is not None:
            return local_decision

        # Remote round-trip
        try:
            resp = self._http.post("/api/v2/check", json=_build_request_body(req))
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

        result = _parse_response(resp.json())
        # Seed the shape cache so future identical-shape calls can resolve
        # locally without round-tripping.
        if result.outcome == "ALLOW":
            self._precheck.record_remote_clear(
                args, tier=str(local.criticality.effect and result.tier or "MEDIUM"),
                exposure=local.criticality.exposure,
            )
        return result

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
        # Drain any buffered receipts before tearing down the HTTP client.
        try:
            self._batcher.flush()
        finally:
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
        precheck: Precheck | None = None,
        local_only: bool = False,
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
        self._precheck = precheck or Precheck()
        self._local_only = local_only

        # Sync uploader called from a thread executor inside flush_async.
        def _upload(payload: list[dict[str, Any]]) -> None:
            if local_only:
                return
            # AsyncClient's batcher uses a synchronous httpx client just
            # for receipts to avoid blocking the event loop on the hot
            # path. Receipts are non-evidence; a brief blocking flush
            # at close() is acceptable.
            import asyncio
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                # Inside a loop — schedule the async POST.
                fut = asyncio.run_coroutine_threadsafe(
                    self._http.post("/api/v2/receipts/batch", json={"receipts": payload}),
                    loop,
                )
                fut.result(timeout=5.0)
            # No-loop fallback: drop on floor; tests use local_only.

        self._batcher = LocalReceiptBatcher(upload=_upload)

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

        args = req.model_dump(exclude_none=True)
        local = self._precheck.evaluate(args)
        local_decision = _maybe_finalize_local(local, args, self._batcher, self._local_only)
        if local_decision is not None:
            return local_decision

        try:
            resp = await self._http.post("/api/v2/check", json=_build_request_body(req))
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

        result = _parse_response(resp.json())
        if result.outcome == "ALLOW":
            self._precheck.record_remote_clear(
                args, tier=str(result.tier or "MEDIUM"),
                exposure=local.criticality.exposure,
            )
        return result

    async def aclose(self) -> None:
        if self._closed:
            return
        await self._http.aclose()
        self._closed = True

    async def __aenter__(self) -> AsyncClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.aclose()
