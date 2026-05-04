"""Phase 14.2 / Slice B / Subtask B5 — framework integration helpers.

Distinct from ``rhetra.adapters`` (which holds framework-specific
GUARD shapes — LangGraph node, MCP server, OpenClaw plugin):
``rhetra.integrations`` is the home for **wrapper** primitives that
take an existing tool / function / chain object and return a
governed version of it.

The doctrine difference:

- ``rhetra.adapters.langgraph`` ships RhetraGuard as a graph node
  that the user composes into their StateGraph.
- ``rhetra.integrations.langchain`` ships RhetraTool that wraps any
  LangChain BaseTool — the wrapper owns execution. There's no way
  to compose around it; if the agent calls the wrapped tool, the
  guard runs.

The reason the doc reaches for "wrapper, not callback" is precisely
this distinction: a callback observes execution; a wrapper controls
it. Enforcement requires control.
"""
