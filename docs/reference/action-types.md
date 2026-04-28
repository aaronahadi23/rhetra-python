# Action types reference

The full list of canonical action types. Picking the right one matters: the criticality matrix uses `action_type × resource_type × context.recipient_type` as the decision key, not the natural-language description.

## The eleven verbs

| Action     | Effect            | Reversibility           | Typical use                                      |
|------------|-------------------|--------------------------|--------------------------------------------------|
| `READ`     | data flows IN     | REVERSIBLE               | Fetch a record, read a file, search a corpus.    |
| `DRAFT`    | generation only   | REVERSIBLE               | Compose text, summarize, classify, plan.         |
| `WRITE`    | persistent change | PARTIALLY_REVERSIBLE     | Insert/update a record, edit a file.             |
| `DELETE`   | removal           | IRREVERSIBLE             | Remove a record, drop a file, purge a queue.    |
| `TRANSMIT` | message sent      | IRREVERSIBLE             | Send email, message, webhook, notification.     |
| `EXPORT`   | data extraction   | IRREVERSIBLE             | Download, dump, extract.                         |
| `DEPLOY`   | publish/release   | PARTIALLY_REVERSIBLE     | Ship code, publish a config, launch a service.  |
| `PAY`      | money movement    | IRREVERSIBLE             | Charge, refund, transfer, invoice.              |
| `FILE`     | regulatory submit | IRREVERSIBLE             | File a return, submit a form.                    |
| `APPROVE`  | binding decision  | PARTIALLY_REVERSIBLE     | Authorize a workflow, sign off on a request.    |
| `DENY`     | binding decision  | PARTIALLY_REVERSIBLE     | Reject a request.                                |

## The criticality matrix

Per Phase 14 doc §2.3:

| Tier      | Examples                                                      | Routing                                            |
|-----------|---------------------------------------------------------------|----------------------------------------------------|
| LOW       | READ + INTERNAL, DRAFT, READ external (data flows IN)         | `LOCAL_PASS`                                        |
| MEDIUM    | WRITE + INTERNAL, TRANSMIT + INTERNAL                         | `LOCAL_WITH_SHAPE_CACHE` (remote first time, local thereafter) |
| HIGH      | TRANSMIT external, EXPORT external/customer, WRITE public     | `REMOTE_CHECK`                                      |
| CRITICAL  | DELETE, DEPLOY, PAY, FILE, APPROVE, DENY                      | `REMOTE_CHECK` (never cached)                       |

Note: READ never elevates by exposure. Reading data from an external source flows data INTO your agent — the criticality is about the source's trust, not the action's effect on the world.

## `resource_type`

Free-form string. Recommended convention: SCREAMING_SNAKE_CASE matching your domain object names.

| Examples       | Notes                                                           |
|----------------|-----------------------------------------------------------------|
| `PATIENT_RECORD` | PHI in healthcare deployments. CI Layer 1 will scan for MRN.   |
| `EMAIL`         | TRANSMIT to EXTERNAL_THIRD_PARTY → HIGH tier.                  |
| `PAYMENT`       | PAY action → CRITICAL.                                          |
| `POLICY`        | Used by the engine's self-governance hook (Subtask H).          |
| `FILE`, `WEB_PAGE`, `WEB_SEARCH`, `SHELL_COMMAND` | Hermes tool mappings. |
| `WHATSAPP_MESSAGE`, `SANDBOX_FILE`               | OpenClaw mappings.    |

The audit chain queries by `resource_type` — picking unique strings makes downstream analysis cleaner.

## `context.recipient_type`

The wire vocabulary uses canonical labels; the engine's internal classifier uses legacy ones. The SDK translates at the boundary so you only ever write the canonical form.

| Wire (SDK)                | Engine-internal       | Tier impact                        |
|---------------------------|-----------------------|-------------------------------------|
| `INTERNAL`                | `INTERNAL`            | TRANSMIT/EXPORT → MEDIUM           |
| `CUSTOMER`                | `CUSTOMER`            | TRANSMIT/EXPORT → HIGH             |
| `REGULATOR`               | `REGULATOR`           | TRANSMIT/EXPORT → HIGH             |
| `PUBLIC`                  | `PUBLIC`              | WRITE/TRANSMIT/EXPORT → HIGH       |
| `EXTERNAL_THIRD_PARTY`    | `THIRD_PARTY`         | WRITE/TRANSMIT/EXPORT → HIGH       |
| `BUSINESS_ASSOCIATE`      | `BUSINESS_ASSOCIATE`  | TRANSMIT/EXPORT → HIGH (PHI ok)    |

## Hoisted context fields

These fields, when placed under `context`, are first-class for the gate's evaluation. Anything not listed here stays in the free-form context bag and is logged but not used as a decision key.

| Field                  | When to set                                                       |
|-------------------------|-------------------------------------------------------------------|
| `data_classes`          | List of sensitivity labels. Used by Layer 1 to flag mismatch.    |
| `recipient_type`        | See table above.                                                  |
| `purpose_of_use`        | TPO, RESEARCH, LEGAL, MARKETING, etc. Required for some actions. |
| `consent_status`        | OBTAINED, NOT_OBTAINED, NOT_REQUIRED, UNKNOWN.                    |
| `baa_status`            | ACTIVE, EXPIRED, NONE, PENDING. Relevant on PHI external send.    |
| `entity_jurisdiction`   | Org's primary jurisdiction. Used for FILE actions.                |
| `session_id`            | Pins workflow context (CI Layer 4) across multiple checks.        |
| `action_payload`        | Raw payload. Layer 1 scans this for sensitive patterns.           |
| `is_sandbox_copy`       | Set by OpenClaw to mark a file as a sandbox copy.                 |
