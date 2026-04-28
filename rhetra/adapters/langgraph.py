"""LangGraph adapter — conditional-edge routing keyed on Rhetra outcomes.

The adapter ships two related primitives:

  • :class:`RhetraGuard`        — a callable that runs a Rhetra check
                                  against the current graph state and
                                  attaches the result under
                                  ``state["rhetra"]``. Designed to be
                                  used as a node in a StateGraph.

  • :func:`rhetra_router`       — a routing function suitable for
                                  ``StateGraph.add_conditional_edges``.
                                  Maps the most recent Rhetra outcome
                                  to a logical edge name. Default
                                  mapping:

                                    ALLOW                → "tool_node"
                                    MODIFY               → "tool_node"
                                    BLOCK                → "block_handler_node"
                                    DATA_GAP             → "data_gap_node"
                                    NEEDS_HUMAN_REVIEW   → "human_review_node"
                                    INDETERMINATE        → "human_review_node"

                                  Callers can override by passing a
                                  custom ``edge_map`` dict.

Why two pieces and not one node: LangGraph's conditional edges expect
a *function* that returns a label, not a node. Decoupling the guard
(which fetches the verdict) from the router (which maps the verdict
to a label) lets users do arbitrary post-check transforms without
re-invoking the SDK.

This module is **the external-facing reference adapter**. Phase 14
ships and tests it; Phase 14B announces it alongside the first
external pilot. The signature is stable; the docstring is the contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from ..client import AsyncClient, Client
from ..types import CanonicalOutcome, CheckResult


# ─── Default edge map ──────────────────────────────────────────────────────

DEFAULT_EDGE_MAP: dict[CanonicalOutcome, str] = {
    "ALLOW": "tool_node",
    "MODIFY": "tool_node",
    "BLOCK": "block_handler_node",
    "DATA_GAP": "data_gap_node",
    "NEEDS_HUMAN_REVIEW": "human_review_node",
    "INDETERMINATE": "human_review_node",
}


# ─── Argument extractor ────────────────────────────────────────────────────
#
# LangGraph state is a dict-like; the user's graph schema is their own. We
# expect a small, well-known set of fields under state["rhetra_request"];
# the adapter never inspects the rest of the state.

CheckArgsExtractor = Callable[[Mapping[str, Any]], dict[str, Any]]


def _default_extract_args(state: Mapping[str, Any]) -> dict[str, Any]:
    """Default extractor: read state["rhetra_request"]. Raises KeyError
    with a clear message if the field is missing — fail loudly so users
    don't silently skip the guard."""
    if "rhetra_request" not in state:
        raise KeyError(
            "RhetraGuard expected state['rhetra_request'] to carry the "
            "structured action (action_type, resource_type, jurisdiction, "
            "domains, context, ...). See docs.rhetra.io/adapters/langgraph."
        )
    req = state["rhetra_request"]
    if not isinstance(req, dict):
        raise TypeError("state['rhetra_request'] must be a dict")
    return dict(req)


# ─── Guard — sync ──────────────────────────────────────────────────────────

@dataclass
class RhetraGuard:
    """Sync graph node. Wrap a `rhetra.Client` and use as a StateGraph
    node — it runs `client.check(**state['rhetra_request'])` and
    attaches the result to ``state['rhetra']``.

    The guard NEVER raises a decision exception; it always returns the
    state with the result attached so the conditional router can decide.
    Transport-level exceptions are re-raised — those are real failures
    the framework should bubble.
    """

    client: Client
    extract_args: CheckArgsExtractor = _default_extract_args
    state_key: str = "rhetra"

    def __call__(self, state: Mapping[str, Any]) -> dict[str, Any]:
        kwargs = self.extract_args(state)
        result = self.client.check(**kwargs)
        new_state = dict(state)
        new_state[self.state_key] = result
        return new_state


# ─── Guard — async ─────────────────────────────────────────────────────────

@dataclass
class AsyncRhetraGuard:
    """Async counterpart of :class:`RhetraGuard`. Use with
    :class:`rhetra.AsyncClient` and ``StateGraph`` nodes that are
    async-aware (LangGraph handles both)."""

    client: AsyncClient
    extract_args: CheckArgsExtractor = _default_extract_args
    state_key: str = "rhetra"

    async def __call__(self, state: Mapping[str, Any]) -> dict[str, Any]:
        kwargs = self.extract_args(state)
        result = await self.client.check(**kwargs)
        new_state = dict(state)
        new_state[self.state_key] = result
        return new_state


# ─── Router (for add_conditional_edges) ────────────────────────────────────

def rhetra_router(
    state: Mapping[str, Any],
    *,
    state_key: str = "rhetra",
    edge_map: Mapping[CanonicalOutcome, str] | None = None,
    fallback: str = "block_handler_node",
) -> str:
    """Map the most recent Rhetra outcome on `state[state_key]` to a
    logical edge name. Returns ``fallback`` when no result is present
    or the outcome isn't in ``edge_map``.

    Use as the routing function passed to
    ``StateGraph.add_conditional_edges``. The third arg is the dict
    mapping edge labels to graph node names.
    """
    result = state.get(state_key)
    if not isinstance(result, CheckResult):
        return fallback
    mapping = dict(edge_map or DEFAULT_EDGE_MAP)
    return mapping.get(result.outcome, fallback)


# ─── Convenience: a single-call factory ────────────────────────────────────

def make_guard_and_router(
    client: Client | AsyncClient,
    *,
    edge_map: Mapping[CanonicalOutcome, str] | None = None,
    extract_args: CheckArgsExtractor | None = None,
) -> tuple[RhetraGuard | AsyncRhetraGuard, Callable[[Mapping[str, Any]], str]]:
    """Build a (guard, router) pair sized to the given client. Routers
    are closed over the edge_map so the caller doesn't have to repeat
    it on every conditional-edges call."""
    if isinstance(client, AsyncClient):
        guard: RhetraGuard | AsyncRhetraGuard = AsyncRhetraGuard(
            client=client,
            extract_args=extract_args or _default_extract_args,
        )
    else:
        guard = RhetraGuard(
            client=client,
            extract_args=extract_args or _default_extract_args,
        )

    final_map = dict(edge_map or DEFAULT_EDGE_MAP)
    state_key = "rhetra"

    def router(state: Mapping[str, Any]) -> str:
        return rhetra_router(state, state_key=state_key, edge_map=final_map)

    return guard, router
