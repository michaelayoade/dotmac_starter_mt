# Changelog — dotmac-sales

## 0.1.0a2 — unreleased

- `AcceptedQuoteHandoffV1.from_payload(payload)`: strict parser and digest
  verifier for the accepted-quote wire payload. It refuses unknown or missing
  keys, non-canonical UUIDs, timestamps and decimal strings, ambiguous line
  identity or order, and any digest that does not match the re-encoded object,
  raising `InvalidAcceptedQuotePayload`.
- `ACCEPTED_QUOTE_DIGEST_DOMAIN_V1` and `ACCEPTED_QUOTE_EVENT_V1` are now
  top-level exports; the digest domain literal and the wire payload are
  unchanged. No migration or model change.
- Producer: `_allocate` never yields a negative share; the remainder goes to
  the last positively weighted line, so a zero-price last line no longer absorbs
  a negative discount or tax residue. Quote totals and HALF_UP rounding are
  unchanged, but per-line discount and tax
  splits change in defective edge cases only: a trailing zero-weight line that
  absorbed a residue, any negative share, and (new) a share larger than its own
  line, which is spilled back into earlier lines. Drafts authored under the
  earlier allocation keep their stored splits until a discount change
  recalculates them; accepting such a draft is refused if the parser would
  refuse the result.
- `accept_quote` round-trips the exact wire payload through
  `AcceptedQuoteHandoffV1.from_payload` before staging, so a naive clock or a
  port returning a non-string actor kind, id or label is refused with
  `AcceptedQuoteInvariantViolation` and no event. An accepted Quote with no
  stored event is refused with `AcceptedQuoteWithoutEvent` (imported history is
  never turned into an event). Producer currency is ASCII `[A-Z]{3}`.
- Parser: after digest verification it refuses `invalid_currency`,
  `non_contiguous_line_positions`, `invalid_money_scale` (money fields carry
  exactly two decimals), `negative_amount` (also unit_price < 0),
  `invalid_quantity` (quantity <= 0; not recalculable, so it gets the re-author
  advice), the root/line
  mismatches `subtotal_mismatch`, `discount_total_mismatch` and
  `tax_total_mismatch`, `line_amount_mismatch` (amount = gross - discount +
  tax) and `line_total_mismatch`. `InvalidAcceptedQuotePayload.reason` carries
  the token.
- `ACCEPTED_QUOTE_PAYLOAD_REASONS`: the fixed, exported set of every reason
  the parser can raise.
- `dotmac_sales.testing.accepted_quote_vectors`: NGN 241.89 known-answer
  vector, changed-content and bad-digest variants.
- `dotmac_sales.testing.accepted_quote_vectors` V2: a cross-product quote with
  opaque explicit refs on both lines and subject, single-rate tax and non-zero
  discount shares on both lines, plus changed-content (stale and recomputed
  digest) and second-event variants. V1 is unchanged. The subject constants are
  named `ACCEPTED_QUOTE_VECTOR_V2_SUBJECT_KIND` and `..._SUBJECT_OPAQUE_ID`.

Allocated version; not yet published. Publication is a separate
`workflow_dispatch` of `release-module.yml`, and no consumer adoption is implied.

## 0.1.0a1

- Product-first port of Sub's Pipeline, Stage, Lead and Quote behavior.
- Versioned, product-neutral `AcceptedQuoteHandoffV1` boundary.
- Exactly-once acceptance through the kernel ledger and transactional outbox.
- Tenant-only `sa` lineage with FORCEd RLS and database-enforced accepted-Quote
  immutability.

This version is not release evidence until all focused Postgres and repo gates pass.
