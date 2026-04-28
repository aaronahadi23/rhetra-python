# MCP server (`rhetra-mcp`)

Rhetra ships a stdio MCP server. Any host that speaks MCP — Claude Code, Cursor, Hermes, custom — can register it as a one-line drop-in.

## Install

```bash
pip install --pre 'rhetra[mcp]'
```

## Register with Claude Code

Add to `~/.config/claude/mcp.json`:

```json
{
  "mcpServers": {
    "rhetra": {
      "command": "rhetra-mcp",
      "env": {
        "RHETRA_API_KEY": "rhetra_org_live_xxxxxxxxxx",
        "RHETRA_BASE_URL": "https://api.rhetra.io"
      }
    }
  }
}
```

Or via the CLI:

```bash
claude mcp add rhetra rhetra-mcp \
  -e RHETRA_API_KEY=rhetra_org_live_xxxxxxxxxx \
  -e RHETRA_BASE_URL=https://api.rhetra.io
```

## Tools

### `check_action`

Primary CI + resolver evaluation. Mirrors `Client.check`.

```json
{
  "actor_id": "agent-1",
  "action_type": "TRANSMIT",
  "resource_type": "EMAIL",
  "jurisdiction": "US-CO",
  "domains": ["HEALTHCARE"],
  "context": { "data_classes": ["PHI"], "recipient_type": "EXTERNAL_THIRD_PARTY" }
}
```

Returns the canonical wire shape (`outcome`, `decision_id`, `ci_receipt_id`, `findings`, etc.).

Decision exceptions are rendered as JSON, never raised across the MCP transport. The host (Claude Code, …) renders them.

### `explain_decision`

Fetch findings + rationale for a past `decision_id`. Phase 18 / 0.1.0a4 ships the full audit chain; until then this returns a structured pointer telling the caller that the rationale is already on the original `check_action` response.

```json
{ "decision_id": "dec_xxx" }
```

## Auth

The MCP server reads `RHETRA_API_KEY` from the env passed by the host config (`mcp.json`). The key never appears in MCP messages — it's pinned to this process at startup.

## Transport

Stdio only. The server never opens a network port. Each MCP host (e.g. Claude Code) spawns `rhetra-mcp` as a subprocess and pipes JSON-RPC over stdin/stdout.
