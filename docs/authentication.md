# Authentication

Rhetra uses **opaque API keys** — random strings without embedded claims. Stored as SHA-256(rawKey) in the database; never logged in full. Key rotation is built-in.

## Format

```
rhetra_<scope>_<env>_<random>
```

| Component | Values                | Notes                                              |
|-----------|-----------------------|----------------------------------------------------|
| `scope`   | `org` \| `agt`        | Org-level keys can provision agent-level keys.     |
| `env`     | `live` \| `test`      | Test keys never read or write production records.  |
| `random`  | 32 url-safe base64    | 192 bits of entropy from `crypto.randomBytes(24)`. |

Examples:

- `rhetra_org_live_AbC3-_dEfGhIjKlMnOpQrStUvWxYz0123_AB`
- `rhetra_agt_test_4MZ-2OWVRzdpFjEcgIixXkrK9LH3DLfDAn`

## Pass the key on every request

```python
import os, rhetra
client = rhetra.Client(api_key=os.environ["RHETRA_API_KEY"])
```

Or set `RHETRA_API_KEY` in the environment and let the SDK pick it up:

```bash
export RHETRA_API_KEY="rhetra_org_live_..."
```

```python
client = rhetra.Client()  # reads RHETRA_API_KEY
```

The SDK validates the format **before** the first request — a malformed key raises immediately, not on the first round-trip.

## Provisioning

In Phase 14, Aaron mints keys directly via `scripts/provision-bootstrap-key.ts` on the droplet. Self-serve provisioning (a dashboard) ships in Phase 14B. The provisioning endpoints exist now and can be called with the master key:

```bash
# One-time: mint the first org-level key.
curl -X POST https://api.rhetra.io/api/v2/api-keys/provision \
  -H "Authorization: Bearer $MASTER_API_KEY" \
  -H "content-type: application/json" \
  -d '{
    "organization_name": "Aaron Internal",
    "prefix": "org",
    "environment": "live",
    "scopes": ["check:write", "check:read", "admin:keys"]
  }'

# Response: { "api_key": { "raw": "rhetra_org_live_...", ... },
#             "warning": "The raw key is returned ONCE. Store it now; ..." }

# After that, mint agent-level keys with the org key:
curl -X POST https://api.rhetra.io/api/v2/api-keys/provision \
  -H "Authorization: Bearer $ORG_KEY" \
  -d '{
    "organization_id": "org_xxx",
    "prefix": "agt",
    "environment": "live",
    "actor_id": "hermes-prod",
    "scopes": ["check:write", "check:read"]
  }'
```

## Revocation

```bash
curl -X POST https://api.rhetra.io/api/v2/api-keys/revoke \
  -H "Authorization: Bearer $ORG_KEY" \
  -d '{"key_id": "key_xxx"}'
```

Revocation propagates within 5 minutes (per-process cache TTL). For instant revocation across all clients, restart the gateway processes.

## Listing

```bash
curl https://api.rhetra.io/api/v2/api-keys \
  -H "Authorization: Bearer $ORG_KEY"
```

Returns `id`, `prefix`, `environment`, `key_last4`, `actor_id`, `scopes`, `expires_at`, `revoked_at`, `created_at`, `last_used_at` — never the raw key or the keyHash.

## Rotation

There's no built-in rotation primitive yet — provision a new key, deploy it, then revoke the old one. Both work concurrently during the rotation window.

```bash
# 1. New key
NEW_KEY=$(curl -s -X POST https://api.rhetra.io/api/v2/api-keys/provision \
  -H "Authorization: Bearer $ORG_KEY" \
  -d '{"organization_id":"org_x","prefix":"agt","environment":"live","actor_id":"hermes-prod"}' \
  | jq -r '.api_key.raw')

# 2. Deploy NEW_KEY to your environment

# 3. Revoke the old key
curl -X POST https://api.rhetra.io/api/v2/api-keys/revoke \
  -H "Authorization: Bearer $ORG_KEY" \
  -d "{\"key_id\":\"$OLD_KEY_ID\"}"
```

## Defense in depth

The Cloudflare Worker forwards requests to the droplet with `X-Rhetra-Edge-Token` (a shared secret). The droplet validates **both** the edge token and the API key. Stealing one without the other yields nothing — see Phase 14 doc §7.4.
