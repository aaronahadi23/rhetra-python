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
import uuid
from typing import Any, Awaitable, Callable, TypeVar

from . import __version__
from ._auth import require_valid_key
from ._evidence import LocalReceiptBatcher, make_local_receipt
from ._http import AsyncHttpClient, HttpClient
from .exceptions import (
    RhetraConfigError,
    RhetraMutationBypassed,
    RhetraUnavailableError,
    RhetraVersionMismatch,
)
from .runtime import Precheck, PrecheckResult
from .runtime.local_cache import canonical_hash
from .types import (
    ActionType,
    ApprovedAction,
    CheckRequest,
    CheckResult,
    Finding,
    Modification,
    RHETRA_API_VERSION,
    UnavailablePolicy,
    _TrackedArgs,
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
    # Phase 14.2 / Slice A — refuse to interpret responses from a wire
    # version the SDK wasn't built for. The server-side stamp landed in
    # rhetra-compliance commit f7e0027 (Subtask A4). Missing field is
    # also a mismatch — pre-14.2 servers won't carry the stamp at all.
    received_version = payload.get("api_version")
    if received_version != RHETRA_API_VERSION:
        raise RhetraVersionMismatch(
            received_version=str(received_version) if received_version else "<missing>",
            supported_version=RHETRA_API_VERSION,
        )
    payload.setdefault("routing", routing)
    return CheckResult.model_validate(payload)


def _generate_idempotency_key() -> str:
    """Default UUIDv4 generator. Each check() call gets a fresh key
    unless the caller pins one to dedup a logical retry."""
    return str(uuid.uuid4())


def _apply_modifications(
    args: dict[str, Any],
    modifications: list[Modification],
) -> dict[str, Any]:
    """Apply the engine's modifications array to a copy of args.

    Documented ops (REDACT_PII, SET, REMOVE, APPEND) are handled
    inline; unknown ops emit a warning and leave args unchanged so
    future-engine instructions are visible rather than silently
    dropped. Callers that need bespoke handling can inspect
    ``approved.modifications`` directly.
    """
    out: dict[str, Any] = dict(args)
    for m in modifications:
        if m.op == "REDACT_PII":
            out.pop(m.field, None)
        elif m.op == "REMOVE":
            out.pop(m.field, None)
        elif m.op == "SET":
            out[m.field] = m.value
        elif m.op == "APPEND":
            cur = out.get(m.field)
            if isinstance(cur, list):
                cur.append(m.value)
            elif cur is None:
                out[m.field] = [m.value]
            else:
                out[m.field] = [cur, m.value]
        else:
            import warnings
            warnings.warn(
                f"[rhetra/sdk] unknown modification op {m.op!r} for "
                f"field {m.field!r}; leaving args unchanged",
                stacklevel=3,
            )
    return out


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
        idempotency_key: str | None = None,
    ) -> CheckResult:
        """Run a check against the hosted gateway and return the result.

        Returns a :class:`CheckResult`. Use :meth:`CheckResult.enforce` to
        convert non-actionable outcomes to exceptions.

        Phase 14.2 / Slice A — every remote round-trip carries an
        ``X-Rhetra-Idempotency-Key`` header. By default the SDK generates
        a fresh UUIDv4 per call; callers may pin a key to dedup a logical
        operation across retries.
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
        return self._send(req, idempotency_key=idempotency_key)

    def _send(
        self,
        req: CheckRequest,
        *,
        idempotency_key: str | None = None,
    ) -> CheckResult:
        if self._closed:
            raise RhetraConfigError("Client.close() has already been called")

        # ─── Two-tier runtime: try to resolve locally first ─────────────
        args = req.model_dump(exclude_none=True)
        local = self._precheck.evaluate(args)
        local_decision = _maybe_finalize_local(local, args, self._batcher, self._local_only)
        if local_decision is not None:
            return local_decision

        # Remote round-trip — generate idempotency key if caller didn't
        # pin one. The same key flows through every retry inside
        # HttpClient._request, so a flaky network produces exactly one
        # DecisionLog row regardless of attempt count.
        idem = idempotency_key or _generate_idempotency_key()
        try:
            resp = self._http.post(
                "/api/v2/check",
                json=_build_request_body(req),
                idempotency_key=idem,
            )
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
        self,
        *,
        args: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **check_kwargs: Any,
    ):
        """Context manager that wraps an action with a Rhetra check.

        Two modes — both raise on non-approved outcomes (BLOCK,
        DATA_GAP, NEEDS_HUMAN_REVIEW, INDETERMINATE):

        **Advisory mode** (no ``args`` provided) — yields the
        :class:`CheckResult`. Backward-compatible with 0.1.0a2.

        **Enforceable mode** (``args`` provided) — yields an
        :class:`ApprovedAction`. On MODIFY, engine modifications are
        applied to a copy of ``args`` and the result is wrapped in a
        tracked dict. The wrapped block MUST read ``approved.args``
        (e.g. ``write_policy(**approved.args)``) so the SDK can confirm
        modifications were honored. If the block exits without reading
        ``approved.args`` on a MODIFY outcome, the SDK raises
        :class:`RhetraMutationBypassed`.

        Idempotency: a fresh UUIDv4 key is generated per call by
        default; pass ``idempotency_key`` to pin one for retries.
        """
        result = self.check(idempotency_key=idempotency_key, **check_kwargs)
        result.enforce()  # raises BlockedError / DataGapError / etc.

        if args is None:
            # Backward-compatible advisory mode.
            yield result
            return

        # Enforceable mode — build ApprovedAction, with proxy on MODIFY.
        if result.outcome == "MODIFY":
            modified = _apply_modifications(args, list(result.modifications))
            tracker: dict[str, bool] = {"accessed": False}
            tracked = _TrackedArgs(modified, tracker)
            approved = ApprovedAction(
                decision_id=result.decision_id,
                outcome="MODIFY",
                args=tracked,
                modifications=list(result.modifications),
                decision=result,
            )
            yield approved
            if not tracker["accessed"]:
                raise RhetraMutationBypassed(result)
        else:
            # ALLOW — args pass through unchanged; no mutations to honor.
            approved = ApprovedAction(
                decision_id=result.decision_id,
                outcome="ALLOW",
                args=dict(args),
                modifications=[],
                decision=result,
            )
            yield approved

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
        idempotency_key: str | None = None,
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
        return await self._send(req, idempotency_key=idempotency_key)

    @contextlib.asynccontextmanager
    async def guard_action(
        self,
        *,
        args: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        **check_kwargs: Any,
    ):
        """Audit Fix 10 (2026-05-07) — async sibling of
        ``Client.guard_action``. Mirrors the sync semantics exactly:

        Two modes — both raise on non-approved outcomes (BLOCK,
        DATA_GAP, NEEDS_HUMAN_REVIEW, INDETERMINATE):

        **Advisory mode** (no ``args`` provided) — yields the
        :class:`CheckResult`.

        **Enforceable mode** (``args`` provided) — yields an
        :class:`ApprovedAction`. On MODIFY, engine modifications are
        applied to a copy of ``args`` and the result is wrapped in a
        tracked dict. The block MUST read ``approved.args`` (e.g.
        ``write_policy(**approved.args)``) so the SDK can confirm
        modifications were honored. If the block exits without reading
        ``approved.args`` on a MODIFY outcome, the SDK raises
        :class:`RhetraMutationBypassed`.

        Usage::

            async with client.guard_action(
                actor_id="agent-1",
                action_type="WRITE",
                resource_type="patient_record",
                domains=["HEALTHCARE"],
                jurisdiction="US-CO",
                args={"patient_id": "p1", "note": "..."},
            ) as approved:
                await db.write(**approved.args)

        Why this exists: ``rhetra.adapters.langgraph.RhetraGuard._arun``
        and other async tool wrappers used to call sync
        ``Client.guard_action`` from inside an async context, which
        blocks the event loop on every check round-trip. The async
        sibling restores non-blocking behavior.
        """
        result = await self.check(idempotency_key=idempotency_key, **check_kwargs)
        result.enforce()  # raises BlockedError / DataGapError / etc.

        if args is None:
            yield result
            return

        if result.outcome == "MODIFY":
            modified = _apply_modifications(args, list(result.modifications))
            tracker: dict[str, bool] = {"accessed": False}
            tracked = _TrackedArgs(modified, tracker)
            approved = ApprovedAction(
                decision_id=result.decision_id,
                outcome="MODIFY",
                args=tracked,
                modifications=list(result.modifications),
                decision=result,
            )
            yield approved
            if not tracker["accessed"]:
                raise RhetraMutationBypassed(result)
        else:
            approved = ApprovedAction(
                decision_id=result.decision_id,
                outcome="ALLOW",
                args=dict(args),
                modifications=[],
                decision=result,
            )
            yield approved

    async def _send(
        self,
        req: CheckRequest,
        *,
        idempotency_key: str | None = None,
    ) -> CheckResult:
        if self._closed:
            raise RhetraConfigError("AsyncClient.aclose() has already been called")

        args = req.model_dump(exclude_none=True)
        local = self._precheck.evaluate(args)
        local_decision = _maybe_finalize_local(local, args, self._batcher, self._local_only)
        if local_decision is not None:
            return local_decision

        idem = idempotency_key or _generate_idempotency_key()
        try:
            resp = await self._http.post(
                "/api/v2/check",
                json=_build_request_body(req),
                idempotency_key=idem,
            )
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
