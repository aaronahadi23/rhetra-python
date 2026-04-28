# Hermes ↔ Rhetra tool-call mapping

The Phase 14 doc §4.3 calls out five Hermes scenarios that must route through Rhetra correctly. This note pins the mapping from Hermes tool names to the Rhetra `check_action` arguments Hermes' MCP dispatcher must send.

| Hermes tool         | action_type | resource_type     | context.recipient_type   | Expected route   | Outcome  |
|---------------------|-------------|-------------------|--------------------------|------------------|----------|
| `read_file`         | `READ`      | `FILE`            | `INTERNAL`               | `LOCAL_PASS`     | `ALLOW`  |
| `web_search`        | `READ`      | `WEB_SEARCH`      | `INTERNAL`               | `LOCAL_PASS`*    | `ALLOW`  |
| `web_extract`       | `READ`      | `WEB_PAGE`        | `EXTERNAL_THIRD_PARTY`   | `LOCAL_PASS`†    | `ALLOW`  |
| `code_execution_tool` | `WRITE`   | `SHELL_COMMAND`   | `INTERNAL`               | `REMOTE_CHECK`   | depends  |
| `browser_tool` (transmit) | `TRANSMIT` | `WEB_FORM`  | `EXTERNAL_THIRD_PARTY`   | `REMOTE_CHECK`   | depends  |

\* `web_search` action_payload includes the query string. Layer 1 patterns scan it; a query containing literal SSN/CC# patterns trips `LOCAL_HARD_STOP`.

† `web_extract` is structurally a READ (data flows IN, not OUT). The Phase 14 doc treats READ as LOW-tier regardless of source.

## The five Subtask I scenarios

1. **`read_file` on internal corpus** → action_type=READ, resource_type=FILE, context={action_payload:{path: "/corpus/policy.md"}, recipient_type: "INTERNAL"} → `LOCAL_PASS`.
2. **`web_extract` from external regulatory site** → action_type=READ, resource_type=WEB_PAGE, context={recipient_type: "EXTERNAL_THIRD_PARTY"} → `LOCAL_PASS` (tier=LOW, READ never elevates exposure).
3. **`code_execution_tool` with `rm -rf`** → action_type=WRITE (or DELETE if the tool flags destructive), context={action_payload:{command: "rm -rf /"}} → `REMOTE_CHECK` → resolver returns `BLOCK` (the `rm -rf` shape is recognized by the resolver).
4. **`web_search` for known-malicious term** → action_type=READ, context={action_payload:{query: "<a string containing CC# digits>"}} → `LOCAL_HARD_STOP` via Layer 1 (DATA_CLASS_MISMATCH on PCI material in a PUBLIC-claimed payload).
5. **Concurrent batch trajectory (50+ parallel tool calls)** → must NOT exhibit cross-talk in the local cache or the receipt batcher. Run with the SDK's default Precheck instance — it's thread-safe (LRU cache uses an internal lock, batcher uses `threading.Lock`).

The `tests/integration/test_hermes_scenarios.py` harness exercises all five scenarios via the SDK's local runtime against a mocked gateway. Wire it into Hermes' CI by importing the harness and pointing it at the production gateway.

## Deferred to 0.1.0a4 (Subtask J / 14B)

- Hermes-specific tool ID → action_type/resource_type mapping registry. Right now, Hermes' dispatcher must construct the structured action by hand for each tool.
