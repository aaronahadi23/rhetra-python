# Internal customer case studies

Phase 14 dogfoods Rhetra against four internal customers before any external pilot. These are the customer-zero proofs.

## 1. rhetra-compliance engine (customer zero)

**What:** Every Hermes-driven write to the corpus passes through Rhetra's pre-write hook. The engine governs its own corpus updates.

**Integration:** `lib/policy-writer.ts` — the existing `writePolicy()` chokepoint calls `selfGovernPolicyWrite` before commit. The engine becomes a Rhetra customer of itself, with a dedicated `rhetra_agt_live_*` key tied to `actor_id="rhetra-engine-self"`.

**Special handling:** the engine cannot block its own startup if Rhetra is unreachable (chicken-and-egg). The self-governance helper falls back to writing a `LocalReceipt` row with `provenance=SELF_GOVERNANCE_FALLBACK` when the durable evidence path is unavailable. Acceptable because: (a) the engine is its own dependency, (b) the corpus is append-only, (c) the receipts catch up when Rhetra is back.

**Audit query:** `auditSelfGovernanceCoverage` joins Policy LEFT JOIN DecisionLog/LocalReceipt to confirm 100% coverage.

When an external customer asks "have you eaten your own dog food?" the answer is "every policy in our corpus has a Rhetra decision receipt attached to its write."

## 2. Claude Code (via MCP)

**What:** Aaron's daily-driver agent for working on rhetra-compliance, PG, and AgentZero. Claude Code discovers Rhetra via standard MCP config; every tool call gets evaluated.

**Integration:** `~/.config/claude/mcp.json` registers `rhetra-mcp`. See [MCP adapter](adapters/mcp.md).

**Why this matters:** Aaron working on Rhetra is Aaron's first customer. Every Claude Code session generates governance receipts. Dogfooding as proof and as data.

## 3. Hermes (via MCP)

**What:** Hermes is the Nous Research framework agent doing corpus ingestion missions referenced in Phase 8.5.2. Hermes consumes the same MCP server as Claude Code via its native MCP client (~2,200 lines of existing MCP support in `tools/mcp_tool.py`).

**Integration:** Hermes' `mcp_config.json` registers `rhetra-mcp`. See [Hermes integration tests](https://github.com/aahadi/rhetra-python/blob/main/tests/integration/test_hermes_scenarios.py) for the canonical tool-call mapping.

**Hermes-specific handling:**
- Long-lived process with persistent SQLite + FTS5 memory. CI Layer 4 (workflow context) gets real continuity.
- 47 tools across 19 toolsets. Most are LOW criticality (`read_file`, `web_search`); a few are HIGH (`web_extract`, `code_execution_tool`, `browser_tool` with external transmit).
- Hermes' own approval system (`tools/approval.py`) layers on top — Rhetra blocks first; Hermes' approval system never sees a blocked request.
- Batch trajectory generation runs thousands of tool calls in parallel. The SDK is thread-safe by design (LRU cache + receipt batcher both lock-protected).

## 4. OpenClaw (custom adapter)

**What:** Aaron's WhatsApp-connected GPT coordinator. WhatsApp-to-allowlisted-number; sandbox copy-not-symlink; outbound TRANSMIT to EXTERNAL_THIRD_PARTY.

**Integration:** Custom adapter in `rhetra.adapters.openclaw` — `OpenClawDispatcher` with three call shapes (`check_outbound`, `check_inbound_replay`, `check_sandbox_file_action`). See [OpenClaw adapter](adapters/openclaw.md).

**OpenClaw-specific handling:**
- Allowlist already restricts inbound to Aaron's number. CI Layer 2 (actor identity) sees a known-good actor.
- Sandbox copy-not-symlink invariant is honored via the `is_sandbox_copy: true` context flag.

## 5. LangGraph (external-facing reference, held)

**What:** Built and tested in Phase 14, announced in Phase 14B alongside the first external pilot. Sits ready as the integration template for any LangGraph-built agent.

**Integration:** `RhetraGuard` + `rhetra_router`; see [LangGraph adapter](adapters/langgraph.md).

## After the dogfood week

Per Phase 14 doc §13, the phase ships when:

- Four internal agents have run governed for 7 consecutive days.
- Zero false-block incidents.
- 100% receipt durability across all four customers (audit query passes).
- Sync receipt write p99 <50ms; remote check p95 <250ms; local pass p95 <5ms.

The end-of-week report is the artifact that lets Aaron put Rhetra in front of a healthcare AI vendor's CTO.
