# dotmac-sales

The sales authority from a qualified Lead through an immutable accepted Quote.
It owns Pipelines, Stages, Leads, append-only origin evidence, Quote authoring,
discount history, Quote lifecycle and exactly-once acceptance.

Acceptance publishes `sales.accepted-quote.v1` with an
`AcceptedQuoteHandoffV1`. The handoff contains a stable subject reference, exact
lines and totals, and a canonical snapshot digest. It never contains or creates
a subscriber, project, work order, invoice or service. Acceptance also makes the
module's own sales order and, through Customers, the customer; the consuming
product owns every consequence beyond that.

Services mutate and flush a caller-owned session. Acceptance reuses the kernel
idempotency ledger and default transactional outbox adapter. Source authority
and port deltas are in `EXTRACTION.toml`, the sales inventories and ADR-0033.

Status: audit-complete and implementation-candidate. Sub remains authoritative
until backfill, shadow comparison, reconciliation and writer cutover pass.

## Acceptance identity and consumer verification

- A Quote is accepted at most once per `(tenant_id, quote_id)`. Accepting an
  already accepted Quote returns the stored `event_id`, timestamp and digest
  with `replayed=True` whatever the `command_id` (`service.py:429`); a repeated
  `command_id` also replays through the kernel ledger (scope
  `service.py:61`, call `service.py:500-511`). The event id is unique per tenant
  (`models.py:196-200`). An accepted Quote is immutable in the service
  (`service.py:796`) and in the database: triggers refuse UPDATE/DELETE on
  accepted quotes and writes to their lines and discount revisions
  (`migrations/versions/sa_0001_sales.py:465-530`).
- Identity is not per revision. The payload carries no Quote revision
  (`contracts.py:270-286`); `discount_revision` (`models.py:220`) is internal
  history and is not emitted. A consumer keys on `event_id` with the digest as
  fingerprint, and separately on `(tenant_id, quote_id)`.
- Imported history is not an accepted-quote source. Only events emitted by
  `accept_quote` are. The PostgreSQL check constraint
  `ck_sales_quotes_accepted_snapshot_complete`
  (`migrations/versions/sa_0001_sales.py:310`) already makes an `accepted`
  Quote without event id, digest and handoff impossible to store.
  `AcceptedQuoteWithoutEvent` (reason `accepted_quote_without_event`) is
  defence in depth for other databases: no V1 event is ever synthesised from
  stored rows and nothing is overwritten. Consumers consume events and never
  scan historical quotes.
- `accept_quote` runs the exact wire payload through the full parser
  (`from_payload`) before staging, so the producer cannot emit what the parser
  refuses; a stored split or a clock or port output that fails it is refused
  with `SalesConflict` (a split until a discount change recalculates it).
- `AcceptedQuoteHandoffV1.from_payload` verifies the digest first, then the
  semantic invariants: ISO-style currency shape (`[A-Z]{3}`, not membership in
  the ISO-4217 list; V1 lines carry no currency, so currency is root-only),
  positions exactly `1..n`, money fields at exactly two decimals, non-negative
  amounts, quantity > 0, root subtotal, discount and tax totals equal to the
  line sums, each line amount equal to gross - discount + tax, and `total`
  equal to both the line amounts and the root arithmetic. Refusals expose
  `.reason`, always a member of `ACCEPTED_QUOTE_PAYLOAD_REASONS`.
- `dotmac_sales.testing.accepted_quote_vectors` holds a producer-free
  known-answer vector (see its docstring).
