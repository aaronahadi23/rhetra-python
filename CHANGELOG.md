# Changelog

All notable changes to `rhetra-python` are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) once
it leaves the alpha label. Until then, the alpha label means the wire
contract may change between releases — see each entry for the breaking-change
note.

## [0.1.0a2] — 2026-04-29

### Changed (BREAKING — URL contract)

- **API path namespace updated.** The hosted gateway moved from `/v1/*` to
  `/api/v2/*` to match the master plan. Every SDK request now POSTs to
  `/api/v2/check`, batches receipts to `/api/v2/receipts/batch`, and so on.
  This is a breaking change for any caller that pinned the previous URLs.
- The change is mechanical (no auth, no body, no response shape changes);
  upgrading is `pip install --upgrade rhetra` plus rebuilding any container
  images. No code in calling applications has to change unless they hardcoded
  the URL directly.

### Affected SDK surface

- `rhetra/client.py` — `Client.check`, `AsyncClient.check`, batch upload of
  `LocalReceipt` rows.
- `rhetra/adapters/mcp.py` — comment refs to `/api/v2/decisions/<id>`.
- `rhetra/runtime/{precheck,classifier}.py` — internal references.
- `docs/{quickstart,authentication,reference/api,two-tier-runtime,
  adapters/mcp,index}.md` — every curl example, base-URL example, and
  endpoint reference rewritten to the new namespace.

### Migration

If you previously called the gateway directly (without the SDK), update
your URL templates:

| Old | New |
|---|---|
| `https://api.rhetra.io/v1/check` | `https://api.rhetra.io/api/v2/check` |
| `https://api.rhetra.io/v1/receipts/batch` | `https://api.rhetra.io/api/v2/receipts/batch` |
| `https://api.rhetra.io/v1/api-keys/provision` | `https://api.rhetra.io/api/v2/api-keys/provision` |
| `https://api.rhetra.io/v1/api-keys/revoke` | `https://api.rhetra.io/api/v2/api-keys/revoke` |
| `https://api.rhetra.io/v1/api-keys` | `https://api.rhetra.io/api/v2/api-keys` |
| `https://api.rhetra.io/v1/health` | `https://api.rhetra.io/api/v2/health` |
| `https://api.rhetra.io/v1/classify` | `https://api.rhetra.io/api/v2/classify` |
| `https://api.rhetra.io/v1/decisions/{id}/proof` | `https://api.rhetra.io/api/v2/decisions/{id}/proof` |
| `https://api.rhetra.io/v1/decisions/verify` | `https://api.rhetra.io/api/v2/decisions/verify` |

If you call only via the SDK (`Client(base_url=…).check(…)`), no application
code changes; the SDK targets the new path on your behalf after upgrade.

The Cloudflare Worker (`rhetra-edge-gateway`) emits `410 Gone` for any
`/v1/*` request after this release. The 410 body points at the new path.

### Authentication

Unchanged. Keys minted with `rhetra_org_live_*` / `rhetra_agt_live_*`
prefixes from 0.1.0a1 still authenticate against the new URLs.

## [0.1.0a1] — 2026-04-28

Initial public alpha — Phase 14 ships the SDK against the hosted gateway
at `/v1/*`. (Renamed in 0.1.0a2.)

- `Client` + `AsyncClient` against `POST /v1/check`.
- Two-tier runtime: local pass for LOW-criticality, remote check for
  material decisions.
- LocalReceipt batch upload to `/v1/receipts/batch`.
- LangGraph + MCP adapters.
- See `docs/index.md` for the full feature list.
