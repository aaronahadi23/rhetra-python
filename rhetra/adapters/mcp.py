"""MCP adapter — exposes Rhetra as an MCP server.

Two tools:

  • check_action      — primary CI + resolver evaluation. Mirrors the
                        Client.check signature with snake_case kwargs.
                        Result returns the canonical wire shape.

  • explain_decision  — fetch findings + rationale for a past
                        decision_id. The full /api/v2/decisions/<id>
                        endpoint ships in Phase 18; until then this
                        tool returns a structured stub describing why
                        a richer rationale is not yet available.

Transport is stdio — the MCP host (Claude Code, Hermes, Cursor, …)
spawns the `rhetra-mcp` console script as a subprocess and pipes
JSON-RPC over stdin/stdout. Our process never opens a network port.

Auth: the API key is read from RHETRA_API_KEY at startup. Each tool
invocation talks to the gateway via the SDK's normal Client; no
additional auth surface is exposed to the MCP host.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from .. import __version__
from ..client import AsyncClient
from ..exceptions import (
    BlockedError,
    DataGapError,
    HumanReviewRequired,
    IndeterminateError,
    InvalidApiKeyError,
    RhetraConfigError,
    RhetraError,
    RhetraUnavailableError,
)


logger = logging.getLogger("rhetra.mcp")


# ─── Tool input schemas (used by list_tools and validation) ────────────────

CHECK_ACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "actor_id": {"type": "string", "description": "Stable identifier for the agent or user"},
        "action_type": {
            "type": "string",
            "enum": [
                "READ", "WRITE", "DELETE", "TRANSMIT", "EXPORT",
                "DEPLOY", "PAY", "FILE", "APPROVE", "DENY", "DRAFT",
            ],
            "description": "Canonical action verb (see docs.rhetra.io/action-types)",
        },
        "resource_type": {
            "type": "string",
            "description": "Domain object the action targets (PATIENT_RECORD, EMAIL, ...)",
        },
        "resource_id": {"type": "string"},
        "natural_language_action": {
            "type": "string",
            "description": "Human-readable description; logged but not used for the decision",
        },
        "jurisdiction": {
            "oneOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string"}},
            ],
        },
        "domains": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "context": {
            "type": "object",
            "description": (
                "Free-form context bag. Hoisted fields the resolver "
                "uses: data_classes, recipient_type, purpose_of_use, "
                "consent_status, baa_status, session_id, action_payload."
            ),
        },
        "organization_id": {"type": "string"},
        "workflow_id": {"type": "string"},
    },
    "required": ["actor_id", "action_type", "resource_type", "jurisdiction", "domains"],
    "additionalProperties": False,
}

EXPLAIN_DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "decision_id": {
            "type": "string",
            "description": "decision_id returned by a prior check_action call",
        },
    },
    "required": ["decision_id"],
    "additionalProperties": False,
}


# ─── Tool handler bodies (test-friendly — pure async, no MCP types here) ───

def _result_to_json(result: Any) -> dict[str, Any]:
    """Serialize a CheckResult to the wire shape MCP hosts can render."""
    return result.model_dump(exclude_none=True)


async def handle_check_action(client: AsyncClient, arguments: dict[str, Any]) -> dict[str, Any]:
    """Translate MCP tool arguments into a Client.check call.

    Catches the SDK's decision-driven exceptions and returns them as
    structured JSON — the host renders them; Rhetra never raises out
    of the MCP boundary.
    """
    try:
        result = await client.check(**arguments)
    except (BlockedError, DataGapError, HumanReviewRequired, IndeterminateError) as e:
        return _result_to_json(e.result)
    except InvalidApiKeyError as e:
        return {
            "error": "invalid_api_key",
            "message": str(e),
            "remediation": (
                "Verify RHETRA_API_KEY in your MCP config matches a "
                "non-revoked, non-expired key for the right environment."
            ),
        }
    except RhetraUnavailableError as e:
        return {
            "error": "rhetra_unavailable",
            "message": str(e),
            "cause": str(e.cause) if e.cause else None,
        }
    except RhetraError as e:
        return {"error": "rhetra_error", "message": str(e)}
    return _result_to_json(result)


async def handle_explain_decision(client: AsyncClient, arguments: dict[str, Any]) -> dict[str, Any]:
    """Phase 18 wires /api/v2/decisions/<id>/explain. Until then, tell the
    host what's available right now (the original CheckResult is
    sufficient evidence for any synchronous tracing concern)."""
    decision_id = arguments.get("decision_id")
    if not decision_id:
        return {"error": "missing_field", "message": "decision_id is required"}
    return {
        "error": "not_yet_available",
        "decision_id": decision_id,
        "message": (
            "explain_decision returns the full audit chain in Phase 18 / "
            "0.1.0a4. Until then, the original check_action response holds "
            "every piece of evidence Rhetra emitted — findings, "
            "ci_receipt_id, decision_log_id, corpus_snapshot_hash, and "
            "the canonical input/output hashes."
        ),
        "suggestion": "Re-run the same check_action call to retrieve the rationale.",
    }


# ─── Server factory ────────────────────────────────────────────────────────

def build_server(client: AsyncClient) -> Any:
    """Build (but do not run) an mcp.Server with both tools registered.

    Importing mcp.server is expensive and pulls in transport packages;
    we keep it inside the factory so unit tests for handle_* work
    without the dependency.
    """
    from mcp.server import Server
    from mcp.types import TextContent, Tool

    server: Any = Server("rhetra-mcp", version=__version__)

    @server.list_tools()  # type: ignore[misc]
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name="check_action",
                description=(
                    "Run a Rhetra compliance check against a structured "
                    "agent action. Returns the canonical outcome (ALLOW, "
                    "BLOCK, MODIFY, INDETERMINATE, DATA_GAP, "
                    "NEEDS_HUMAN_REVIEW) plus findings, decision_id, and "
                    "ci_receipt_id."
                ),
                inputSchema=CHECK_ACTION_SCHEMA,
            ),
            Tool(
                name="explain_decision",
                description=(
                    "Fetch the rationale + findings for a past "
                    "decision_id. Phase 18 ships the full audit chain; "
                    "0.1.0a3 returns a structured pointer to the "
                    "original check_action response."
                ),
                inputSchema=EXPLAIN_DECISION_SCHEMA,
            ),
        ]

    @server.call_tool()  # type: ignore[misc]
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
        if name == "check_action":
            payload = await handle_check_action(client, arguments)
        elif name == "explain_decision":
            payload = await handle_explain_decision(client, arguments)
        else:
            payload = {"error": "unknown_tool", "message": f"Unknown tool: {name}"}
        return [TextContent(type="text", text=json.dumps(payload, indent=2))]

    return server


async def serve(client: AsyncClient | None = None) -> None:
    """Run the stdio transport. Used by the rhetra-mcp console script.

    The host process stdio-pipes JSON-RPC into us; we never open a
    socket. Auth lives in RHETRA_API_KEY; if missing, we fail loudly
    at client construction so the host sees a clean error in stderr.
    """
    from mcp.server.stdio import stdio_server

    own_client = client is None
    if client is None:
        api_key = os.environ.get("RHETRA_API_KEY")
        if not api_key:
            raise RhetraConfigError(
                "RHETRA_API_KEY is required for rhetra-mcp. Set it in "
                "the MCP host config (e.g. ~/.config/claude/mcp.json env block)."
            )
        base_url = os.environ.get("RHETRA_BASE_URL") or "https://api.rhetra.io"
        client = AsyncClient(api_key=api_key, base_url=base_url)

    server = build_server(client)
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        if own_client:
            await client.aclose()


def rhetra_mcp_main() -> int:
    """Console-script entry point. Replaces the 0.1.0a1 stub."""
    import asyncio

    logging.basicConfig(
        level=os.environ.get("RHETRA_LOG_LEVEL", "WARNING"),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    try:
        asyncio.run(serve())
        return 0
    except RhetraConfigError as e:
        print(f"rhetra-mcp: configuration error — {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
