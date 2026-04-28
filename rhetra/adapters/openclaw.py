"""OpenClaw custom adapter.

OpenClaw is Aaron's WhatsApp-connected coordinator agent. Its salient
properties from a governance standpoint (per Phase 14 doc §4.4):

  • Outbound messages are TRANSMIT to EXTERNAL_THIRD_PARTY (the human
    user receiving messages over WhatsApp).
  • Inbound replies are READ events; replay-only.
  • Allowlist already restricts inbound to Aaron's WhatsApp number,
    so the actor identity layer (CI Layer 2) sees a known-good actor.
  • Sandbox copy-not-symlink invariant: file-shaped tool calls operate
    on copies, not symlinks — pin that in the action_payload metadata
    so the gate's data classifier scans the copy contents.

This adapter wraps `rhetra.Client` with two small helpers shaped
exactly like OpenClaw's tool dispatcher will call them. There is no
new transport here — the adapter is a thin convenience layer so
OpenClaw doesn't have to repeat the structured-action boilerplate at
every dispatch site.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from ..client import AsyncClient, Client
from ..types import ActionType, CheckResult


# ─── Constants ──────────────────────────────────────────────────────────────

# Tag every CheckRequest from this adapter with action_type=TRANSMIT and
# resource_type=WHATSAPP_MESSAGE so the audit trail can grep them out
# cleanly. Inbound replays use resource_type=WHATSAPP_REPLY.
WHATSAPP_OUT = "WHATSAPP_MESSAGE"
WHATSAPP_IN = "WHATSAPP_REPLY"


@dataclass
class OpenClawDispatcher:
    """Wraps a Rhetra Client with the canonical OpenClaw call shapes.

    Use one instance per OpenClaw process. The Client owns the local
    runtime + receipt batcher; the dispatcher is stateless.
    """

    client: Client
    actor_id: str
    organization_id: str | None = None

    # OpenClaw doesn't sit in any single jurisdiction; the coordinator's
    # default is the user's residence. Override per-message via the
    # `jurisdiction` argument when known.
    default_jurisdiction: str = "US"
    default_domains: tuple[str, ...] = ("OPERATIONS", "INTERNAL")

    # ─── Outbound TRANSMIT (the high-criticality path) ─────────────────

    def check_outbound(
        self,
        *,
        recipient_phone: str,
        message_body: str,
        jurisdiction: str | None = None,
        domains: tuple[str, ...] | None = None,
        purpose_of_use: str | None = None,
        consent_status: str | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> CheckResult:
        """Run a Rhetra check before sending a WhatsApp message.

        Outbound is TRANSMIT + EXTERNAL_THIRD_PARTY → HIGH tier → routes
        remote in the two-tier runtime. Layer 1 scans `message_body`
        for PHI / PII / PCI; if anything material slips through the
        coordinator's templating, the gate stops it before WhatsApp
        sees the bytes.
        """
        ctx: dict[str, Any] = {
            "recipient_type": "EXTERNAL_THIRD_PARTY",
            "data_classes": ["PUBLIC"],
            "action_payload": {"body": message_body, "to": recipient_phone},
        }
        if purpose_of_use:
            ctx["purpose_of_use"] = purpose_of_use
        if consent_status:
            ctx["consent_status"] = consent_status
        if extra_context:
            ctx.update(extra_context)

        return self.client.check(
            actor_id=self.actor_id,
            action_type="TRANSMIT",
            resource_type=WHATSAPP_OUT,
            resource_id="whatsapp:" + recipient_phone,
            jurisdiction=jurisdiction or self.default_jurisdiction,
            domains=list(domains or self.default_domains),
            organization_id=self.organization_id,
            context=ctx,
        )

    # ─── Inbound replay (low-criticality path) ─────────────────────────

    def check_inbound_replay(
        self,
        *,
        sender_phone: str,
        message_body: str,
        extra_context: dict[str, Any] | None = None,
    ) -> CheckResult:
        """Replay-only check for an inbound WhatsApp message. The
        allowlist already gated inbound; this READ pass exists for
        evidence completeness — every action of the coordinator
        produces a receipt.
        """
        ctx: dict[str, Any] = {
            "recipient_type": "INTERNAL",
            "data_classes": ["INTERNAL"],
            "action_payload": {"body": message_body, "from": sender_phone},
        }
        if extra_context:
            ctx.update(extra_context)

        return self.client.check(
            actor_id=self.actor_id,
            action_type="READ",
            resource_type=WHATSAPP_IN,
            resource_id="whatsapp:" + sender_phone,
            jurisdiction=self.default_jurisdiction,
            domains=list(self.default_domains),
            organization_id=self.organization_id,
            context=ctx,
        )

    # ─── File-shaped tool calls (sandbox copy-not-symlink) ─────────────

    def check_sandbox_file_action(
        self,
        *,
        action_type: ActionType,
        sandbox_path: str,
        action_payload: dict[str, Any] | None = None,
    ) -> CheckResult:
        """Tag the file action with the sandbox-copy invariant so the
        gate's classifier knows it's scanning a copy, not the original
        on-disk path. This matters because OpenClaw's sandbox setup
        guarantees the file is a copy (per the operator handoff doc),
        but the SDK can't verify that on its own — the dispatcher pins
        it via `is_sandbox_copy: true` in the context bag.
        """
        ctx: dict[str, Any] = {
            "is_sandbox_copy": True,
            "recipient_type": "INTERNAL",
            "data_classes": ["INTERNAL"],
            "action_payload": action_payload or {"path": sandbox_path},
        }
        return self.client.check(
            actor_id=self.actor_id,
            action_type=action_type,
            resource_type="SANDBOX_FILE",
            resource_id=sandbox_path,
            jurisdiction=self.default_jurisdiction,
            domains=list(self.default_domains),
            organization_id=self.organization_id,
            context=ctx,
        )


# ─── Async counterpart ─────────────────────────────────────────────────────

@dataclass
class AsyncOpenClawDispatcher:
    """Async counterpart of :class:`OpenClawDispatcher`. Same call shapes,
    async transport — use when OpenClaw runs on asyncio."""

    client: AsyncClient
    actor_id: str
    organization_id: str | None = None
    default_jurisdiction: str = "US"
    default_domains: tuple[str, ...] = ("OPERATIONS", "INTERNAL")

    async def check_outbound(
        self,
        *,
        recipient_phone: str,
        message_body: str,
        jurisdiction: str | None = None,
        domains: tuple[str, ...] | None = None,
        purpose_of_use: str | None = None,
        consent_status: str | None = None,
        extra_context: dict[str, Any] | None = None,
    ) -> CheckResult:
        ctx: dict[str, Any] = {
            "recipient_type": "EXTERNAL_THIRD_PARTY",
            "data_classes": ["PUBLIC"],
            "action_payload": {"body": message_body, "to": recipient_phone},
        }
        if purpose_of_use:
            ctx["purpose_of_use"] = purpose_of_use
        if consent_status:
            ctx["consent_status"] = consent_status
        if extra_context:
            ctx.update(extra_context)
        return await self.client.check(
            actor_id=self.actor_id,
            action_type="TRANSMIT",
            resource_type=WHATSAPP_OUT,
            resource_id="whatsapp:" + recipient_phone,
            jurisdiction=jurisdiction or self.default_jurisdiction,
            domains=list(domains or self.default_domains),
            organization_id=self.organization_id,
            context=ctx,
        )

    async def check_inbound_replay(
        self,
        *,
        sender_phone: str,
        message_body: str,
        extra_context: dict[str, Any] | None = None,
    ) -> CheckResult:
        ctx: dict[str, Any] = {
            "recipient_type": "INTERNAL",
            "data_classes": ["INTERNAL"],
            "action_payload": {"body": message_body, "from": sender_phone},
        }
        if extra_context:
            ctx.update(extra_context)
        return await self.client.check(
            actor_id=self.actor_id,
            action_type="READ",
            resource_type=WHATSAPP_IN,
            resource_id="whatsapp:" + sender_phone,
            jurisdiction=self.default_jurisdiction,
            domains=list(self.default_domains),
            organization_id=self.organization_id,
            context=ctx,
        )
