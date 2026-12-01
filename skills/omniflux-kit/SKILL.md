---
name: omniflux-kit
description: Use when writing backend integration code in an Anexa Digital system (Omnipax, OmniTrax, the Omniflux hub, a customer repo omniflux-<customer>) — calling another system over HTTP, Dynamics 365 F&O, an outbox, signed webhooks, pgmq, encrypted settings, or Logfire — so the generic part comes from omniflux-kit and the rules (no blind retries, compact observability, closed contracts) hold everywhere.
---

# omniflux-kit: the method

## First question: generic or specific?

- Generic (another customer could use it unchanged): it goes to `omniflux-kit` first, a new tag is published, the
  system moves to it with `scripts/use-kit.sh vX.Y.Z`. Never copy kit code into a system.
- Specific to a customer (entity names, mappings, homologations, flows): the customer repo `omniflux-<customer>`.
- Specific to a product (its domain, its screens, the contracts of the events it emits): the product.

## Calling another system

- Always through `omniflux_kit.http.HttpClient` (httpx2). One client per destination, with its requests per minute.
  Pass `on_call` and keep every `Call` in your own table (the hub's `attempt`, a system's delivery attempts).
- The client never retries. After a failure: `outcomes.next_step(outcome, reach, idempotent=...)`.
  - A write that is not idempotent and may have arrived (no answer, 5xx) is `unconfirmed`: search the destination
    first; send again only if it is not there. Never loop on a POST.
  - 429 waits what Retry-After says; 403 and a guard refusal are configuration (`dead`); other 4xx are `rejected`.
- Dynamics: `omniflux_dynamics.DynamicsClient`. Search before every create (`find`). Custom services with `service`.
  The guard refuses production from a non-production server; never work around it.

## Events and the outbox

- Emit a business document with the destination's codes resolved, in the same transaction as the fact:
  `OutboxStore.enqueue(...)` with `idempotency_key(aggregate_type, aggregate_id, revision, action)`.
- Payloads are Pydantic models registered in a `ContractRegistry` (`extra="forbid"`, frozen); a breaking change is a
  new version registered next to the old one; keep a golden envelope per (type, version) in the tests.
- The `Relay` hands events to the hub signed (Standard Webhooks); callbacks are verified with `webhooks.verify`
  accepting the secrets in force (two while rotating).

## Observability (compact)

- Business facts: `observability.business_span(name, **attrs)` (takes time) or `business_event(name, **attrs)` (a
  moment). Fixed names; attributes only from `BUSINESS_ATTRIBUTES`. One span per delivery, not per step.
- Calls are spans at `calls` (the `HttpClient` does it). Everything else is `debug`. Never bodies, headers, secrets
  or personal data. A loop that found no work emits nothing.
- To diagnose, raise one scope for a while (`Override.for_hours("connection", code, Level.CALLS, 2, now=...)`), never
  the whole service. Run work under `observability.scope(connection=..., flow=..., system=..., agent=...)`.

## Secrets and queues

- `SecretBox(master_key, info=b"<the info this system already uses>")`; scope and key bind each ciphertext.
- pgmq only wakes workers; the truth is in tables. Send in the same transaction as the rows.

## Tests

- `omniflux_kit.testing`: `RecordingTransport`, `respond`, `failing(httpx2.ConnectError | httpx2.ReadTimeout)`,
  `spans(Level...)` to assert what a level keeps. `omniflux_dynamics.testing.DynamicsStub` for Dynamics (faults:
  `status`, `after_write`, `refused_connection`, `retry_after`). Never `respx` or `pytest-httpx`.
- Test the unconfirmed path of every write: answer lost after the write → found by the search → not sent twice.
