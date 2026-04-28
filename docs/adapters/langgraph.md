# LangGraph adapter

```python
from langgraph.graph import END, START, StateGraph
import rhetra
from rhetra.adapters.langgraph import RhetraGuard, rhetra_router

class State(TypedDict, total=False):
    rhetra_request: dict[str, Any]   # the structured action
    rhetra: rhetra.CheckResult        # filled by the guard
    # ... your app-specific fields

client = rhetra.Client()
guard = RhetraGuard(client=client)

def tool_node(state):
    # ... do the actual work
    return state

def block_handler_node(state):
    # ... surface the block to the operator
    return state

def human_review_node(state):
    # ... route to manual review
    return state

def data_gap_node(state):
    # ... ask the agent to resubmit with the missing fields
    return state

graph = StateGraph(State)
graph.add_node("rhetra_guard", guard)
graph.add_node("tool_node", tool_node)
graph.add_node("block_handler_node", block_handler_node)
graph.add_node("human_review_node", human_review_node)
graph.add_node("data_gap_node", data_gap_node)
graph.add_edge(START, "rhetra_guard")
graph.add_conditional_edges(
    "rhetra_guard",
    rhetra_router,
    {
        "tool_node": "tool_node",
        "block_handler_node": "block_handler_node",
        "human_review_node": "human_review_node",
        "data_gap_node": "data_gap_node",
    },
)
for terminal in ("tool_node", "block_handler_node",
                 "human_review_node", "data_gap_node"):
    graph.add_edge(terminal, END)

wf = graph.compile()
result = wf.invoke({"rhetra_request": {
    "actor_id": "agent-1",
    "action_type": "TRANSMIT",
    "resource_type": "EMAIL",
    "jurisdiction": "US-CO",
    "domains": ["HEALTHCARE"],
    "context": {...},
}})
```

## Default outcome → edge map

| Outcome              | Default edge name        |
|----------------------|--------------------------|
| `ALLOW`              | `tool_node`              |
| `MODIFY`             | `tool_node`              |
| `BLOCK`              | `block_handler_node`     |
| `DATA_GAP`           | `data_gap_node`          |
| `NEEDS_HUMAN_REVIEW` | `human_review_node`      |
| `INDETERMINATE`      | `human_review_node`      |

## Override the edge map

```python
custom_map = {
    "ALLOW": "happy_path",
    "BLOCK": "block_path",
    "MODIFY": "happy_path",  # auto-apply mods then proceed
    # other outcomes fall through to fallback
}

graph.add_conditional_edges(
    "rhetra_guard",
    lambda s: rhetra_router(s, edge_map=custom_map, fallback="block_path"),
    {"happy_path": "tool_node", "block_path": "block_handler"},
)
```

## Async

`AsyncRhetraGuard` for async-aware graphs:

```python
from rhetra import AsyncClient
from rhetra.adapters.langgraph import AsyncRhetraGuard

async with AsyncClient() as client:
    guard = AsyncRhetraGuard(client=client)
    graph.add_node("rhetra_guard", guard)
```

LangGraph runs async nodes natively when its outer driver is async; otherwise stick with the sync `RhetraGuard`.
