# Outcome semantics

Rhetra returns one of six canonical outcomes on every check. The SDK's `result.enforce()` raises a typed exception for each non-actionable one.

## The six

### `ALLOW`

The action is permitted as-is. Proceed.

```python
if result.outcome == "ALLOW":
    do_the_thing()
```

### `MODIFY`

The action is permitted with the modifications attached. The SDK does **not** auto-apply — you decide whether to apply and proceed. The modifications come from the resolver's analysis (e.g. "send the email but redact the phone number").

```python
if result.outcome == "MODIFY":
    for mod in result.modifications:
        # Apply mod to your action — caller's choice.
        ...
    do_the_thing_with_modifications()
```

### `BLOCK`

The action is prohibited by the corpus. `result.findings` carries the citation chain explaining why.

```python
if result.outcome == "BLOCK":
    surface_to_operator(
        message=result.findings[0].message,
        citations=result.findings,
    )
```

`result.enforce()` raises `BlockedError`, which exposes `e.findings`, `e.decision_id`, and `e.ci_receipt_id`.

### `DATA_GAP`

The resolver needs additional context fields before it can decide. The fix is *machine-fixable* — no human in the loop required. `result.context_requests` lists the fields the agent should resubmit with.

```python
if result.outcome == "DATA_GAP":
    extra = {}
    for req in result.context_requests:
        extra[req.field] = ask_operator(req.reason)
    return client.check(..., context={**original_context, **extra})
```

`result.enforce()` raises `DataGapError`. `e.context_requests` is the same list; `e.missing_fields` is the flat field name list.

### `NEEDS_HUMAN_REVIEW`

The CI gate hard-stopped (e.g. PHI flowing to a non-BAA recipient) or the resolver could not deterministically rule on the action and requires manual escalation. **Never retry without a human.**

```python
if result.outcome == "NEEDS_HUMAN_REVIEW":
    route_to_review_queue(
        decision_id=result.decision_id,
        reason=result.reason,
        findings=result.findings,
    )
```

`result.enforce()` raises `HumanReviewRequired`.

### `INDETERMINATE`

The legal question itself is genuinely unresolved on the available evidence. Distinct from `DATA_GAP` — there is no specific missing field; the underlying question is ambiguous in the corpus.

```python
if result.outcome == "INDETERMINATE":
    # The corpus doesn't give a clear answer. Add facts or escalate.
    route_to_legal_review(...)
```

`result.enforce()` raises `IndeterminateError`.

## The `enforce()` matrix

| Outcome              | `result.enforce()` does                |
|----------------------|----------------------------------------|
| `ALLOW`              | returns `result` (chainable)          |
| `MODIFY`             | returns `result` — caller chooses     |
| `BLOCK`              | raises `BlockedError`                  |
| `DATA_GAP`           | raises `DataGapError`                  |
| `NEEDS_HUMAN_REVIEW` | raises `HumanReviewRequired`           |
| `INDETERMINATE`      | raises `IndeterminateError`            |

## Transport-level errors

These are distinct from decision exceptions. They indicate the gateway never produced a verdict.

### `RhetraUnavailableError`

The gateway is unreachable — connection refused, 5xx, retries exhausted. Network failure is **not** legal indeterminacy; the SDK does not synthesize an outcome on transport failure. Configure `unavailable_policy` if you want different behavior:

- `"raise"` (default) — raise `RhetraUnavailableError`.
- `"block"` — return synthetic `BLOCK` with `reason="Rhetra gateway unreachable; failing closed by policy"`.
- `"allow_dev_only"` — return synthetic `ALLOW` with a warning. Refuses to run if `RHETRA_ENV=production`.

### `DurableEvidenceWriteError`

A subclass of `RhetraUnavailableError`. The gateway returned 503 because it could not write a durable evidence row (ContextIntegrityReceipt or DecisionLog). The check ran but no decision was emitted — retry with backoff.

### `InvalidApiKeyError`

The gateway returned 401. Verify the key is correct, not revoked, and that `live` vs `test` matches your environment.

## Transport vs decision exception hierarchy

```
RhetraError
├── BlockedError
├── DataGapError
├── HumanReviewRequired
├── IndeterminateError
├── RhetraUnavailableError
│   └── DurableEvidenceWriteError
├── InvalidApiKeyError
└── RhetraConfigError
```

`except RhetraError` catches all of them. Catching the base class and inspecting the type is a reasonable pattern when you want one handler:

```python
try:
    result = client.check(...).enforce()
except rhetra.RhetraError as e:
    log_and_route(e)
```
