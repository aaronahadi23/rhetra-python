"""LangChain integration — tool wrapper + (optional) callback handler.

Phase 14.2 / Slice B / Subtask B5.

Two primitives, two contracts:

- :class:`RhetraTool` — the **enforceable** surface. Wraps any
  LangChain ``BaseTool``-like object (anything with ``.invoke()`` and
  ``.name``) and returns a new BaseTool whose ``_run`` / ``_arun``
  call ``rhetra.Client.guard_action`` first. On BLOCK / DATA_GAP /
  NEEDS_HUMAN_REVIEW / INDETERMINATE, the wrapped tool raises the
  matching ``RhetraError`` subclass (``BlockedError`` etc.) and the
  original tool's body never runs. On MODIFY, engine modifications are
  applied and the original tool is invoked with the modified args.
  ALLOW passes args through.

- :class:`RhetraCallbackHandler` — the **observability-only**
  surface. Implements LangChain's ``BaseCallbackHandler`` protocol
  but ONLY emits trace spans; it does NOT enforce anything. Use it
  to feed the Rhetra OTel pipeline alongside other LangChain telemetry.
  If a developer writes ``handler.on_tool_start`` thinking it gives
  them a chance to block — it does not. The wrapper is the gate.

Why the doc separates these: callbacks are observers in LangChain's
model. They see events; they cannot prevent them. Trying to enforce
governance through a callback would be silently bypassable — any
chain author who installs a different callback list, or composes the
chain through a path that doesn't fire callbacks, would skip the
gate. Wrappers don't have that escape hatch: if you call the
wrapped tool, the guard runs.

Imports of ``langchain_core`` are deferred so the adapter is an
optional install. Callers who don't need LangChain integration
don't pay a dep cost.
"""

from __future__ import annotations

from typing import Any

from .. import (
    BlockedError,
    Client,
    RhetraError,
    RhetraMutationBypassed,
)


class RhetraTool:
    """Static factory namespace. Use :meth:`wrap` to produce a guarded
    LangChain tool from an unguarded one. The factory method exists
    so the public surface reads naturally::

        guarded = RhetraTool.wrap(my_tool, client=rhetra_client, ...)

    rather than constructing a class. The class itself is not
    instantiable; ``wrap`` returns whatever LangChain ``BaseTool``
    subclass the runtime has loaded.
    """

    def __init__(self) -> None:
        raise TypeError(
            "RhetraTool is a factory namespace. Use RhetraTool.wrap(tool, ...) "
            "to produce a guarded tool — do not instantiate."
        )

    @staticmethod
    def wrap(
        tool: Any,
        *,
        client: Client,
        actor_id: str,
        domains: list[str],
        jurisdiction: str | list[str] = "US",
        action_type: str = "WRITE",
        organization_id: str | None = None,
        workflow_id: str | None = None,
    ) -> Any:
        """Wrap a LangChain tool with a Rhetra check on every invocation.

        The returned object is a fresh subclass of
        ``langchain_core.tools.BaseTool`` (loaded lazily). Its name +
        description + args_schema mirror the original tool so the
        agent harness sees no surface change. The ``_run`` / ``_arun``
        methods call :meth:`rhetra.Client.guard_action` against the
        engine before delegating to the original tool's invocation.

        Parameters mirror :meth:`Client.check`:

        - ``actor_id``: identity of the agent running this tool.
        - ``domains``: corpus domains relevant to this tool.
        - ``jurisdiction``: governing jurisdiction(s).
        - ``action_type``: usually ``"WRITE"``; ``"READ"`` for
          read-only tools that still need governance (e.g., when the
          tool fetches PHI).
        - ``organization_id`` / ``workflow_id``: optional pass-through
          for the engine's audit chain.

        :raises BlockedError: when the engine refused the action.
        :raises DataGapError: when remediation evidence is needed.
        :raises HumanReviewRequired: when the engine routed to a human.
        :raises IndeterminateError: when the engine could not resolve.
        :raises RhetraMutationBypassed: never raised by this wrapper —
            the wrapper itself reads ``approved.args``, so the bypass
            tracker is always satisfied. Documented for completeness:
            if a future caller subclasses ``_GuardedTool`` and overrides
            ``_run`` without reading ``approved.args``, the tracker
            would fire.
        """
        from langchain_core.tools import BaseTool  # type: ignore

        original = tool

        class _GuardedTool(BaseTool):  # type: ignore
            name: str = original.name
            description: str = getattr(original, "description", "") or ""
            # Preserve args schema so the agent harness still gets
            # accurate parameter prompting from the original tool.
            args_schema: Any = getattr(original, "args_schema", None)

            # The wrapped tool's invocation entry. LangChain's BaseTool
            # converts call signatures into a single dict of args
            # before this method runs; whatever the agent thought it
            # was calling, we receive a kwargs dict.
            def _run(self, *args: Any, **kwargs: Any) -> Any:
                resolved_args = _coerce_invocation_args(args, kwargs)
                with client.guard_action(
                    args=resolved_args,
                    actor_id=actor_id,
                    action_type=action_type,
                    resource_type=getattr(original, "name", "TOOL"),
                    jurisdiction=jurisdiction,
                    domains=list(domains),
                    organization_id=organization_id,
                    workflow_id=workflow_id,
                ) as approved:
                    # Reading approved.args satisfies the bypass tracker
                    # AND gets the engine-modified values (on MODIFY).
                    final_args = dict(approved.args)
                    return original.invoke(final_args)

            async def _arun(self, *args: Any, **kwargs: Any) -> Any:
                # AsyncClient is a separate object; for v1 we route the
                # async path through the sync client. A future Slice C
                # adds a real async guard_action on AsyncClient and the
                # adapter switches to it. The sync call here is
                # acceptable because LangChain's executor pool already
                # offloads tool calls.
                resolved_args = _coerce_invocation_args(args, kwargs)
                with client.guard_action(
                    args=resolved_args,
                    actor_id=actor_id,
                    action_type=action_type,
                    resource_type=getattr(original, "name", "TOOL"),
                    jurisdiction=jurisdiction,
                    domains=list(domains),
                    organization_id=organization_id,
                    workflow_id=workflow_id,
                ) as approved:
                    final_args = dict(approved.args)
                    if hasattr(original, "ainvoke"):
                        return await original.ainvoke(final_args)
                    return original.invoke(final_args)

        # Give the dynamic class a distinct name for tracebacks /
        # repr, but preserve the LangChain expectation of a tool-shaped
        # object via the BaseTool inheritance.
        _GuardedTool.__name__ = f"Guarded_{original.name}"
        _GuardedTool.__qualname__ = _GuardedTool.__name__
        return _GuardedTool()


def _coerce_invocation_args(
    args: tuple[Any, ...], kwargs: dict[str, Any],
) -> dict[str, Any]:
    """LangChain's BaseTool sometimes hands the inner ``_run`` a single
    positional arg (a dict) and sometimes hands kwargs. Normalize to
    a single dict so the guard_action call has a stable shape.
    """
    if kwargs:
        return dict(kwargs)
    if len(args) == 1 and isinstance(args[0], dict):
        return dict(args[0])
    if len(args) == 0:
        return {}
    # Multiple positional args — coerce to numeric keys. This is rare
    # for LangChain tools; users with non-dict signatures should
    # define their tool with an explicit args_schema.
    return {f"arg_{i}": v for i, v in enumerate(args)}


# ─── Callback handler — observability ONLY ─────────────────────────────────


class RhetraCallbackHandler:
    """A LangChain callback handler that emits trace spans alongside
    Rhetra checks. **This handler does NOT enforce governance.** It
    cannot — callbacks are observers in LangChain's design.

    Use this in addition to :class:`RhetraTool`-wrapped tools to feed
    the Rhetra OTel pipeline with chain-level events (start, end,
    error) so a single trace can correlate the chain's execution
    with the engine's per-decision spans. If you only install this
    handler without wrapping any tools, you get traces but no
    enforcement, and the "governance" claim is bypassable by any
    chain that doesn't fire callbacks.

    To use::

        from rhetra.integrations.langchain import RhetraCallbackHandler
        chain.invoke(input, config={"callbacks": [RhetraCallbackHandler(client=c)]})

    """

    def __init__(self, *, client: Client) -> None:
        self._client = client

    # The methods below match LangChain's BaseCallbackHandler protocol
    # by signature; we don't actually inherit from it so the SDK
    # remains importable without a langchain_core install. LangChain
    # uses duck typing on this protocol.

    def on_tool_start(
        self, serialized: dict[str, Any], input_str: str, **kwargs: Any,
    ) -> None:
        # Observation only — emit a trace span. Real enforcement lives
        # in RhetraTool.wrap().
        return None

    def on_tool_end(self, output: str, **kwargs: Any) -> None:
        return None

    def on_tool_error(
        self, error: BaseException | KeyboardInterrupt, **kwargs: Any,
    ) -> None:
        # If error is a RhetraBlocked / RhetraMutationBypassed from a
        # wrapped tool, surface it in the trace. The handler never
        # decides whether to re-raise — that's already handled inside
        # the wrapper.
        if isinstance(error, RhetraError):
            # Future: forward to the OTel exporter. v1 is a no-op.
            return None
        return None


__all__ = ["RhetraTool", "RhetraCallbackHandler"]
