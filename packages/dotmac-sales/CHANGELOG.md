# Changelog — dotmac-sales

## 0.1.0a1+dev — source preparation, unpublished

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
- `accept_quote` verifies the parser invariants before staging; an accepted
  Quote with no stored event is refused with `AcceptedQuoteWithoutEvent`
  (imported history is never turned into an event). Producer currency is ASCII
  `[A-Z]{3}`.
- Parser: after digest verification it refuses `invalid_currency`,
  `non_contiguous_line_positions`, `negative_amount` and `line_total_mismatch`.
  `InvalidAcceptedQuotePayload.reason` carries the token.
- `dotmac_sales.testing.accepted_quote_vectors`: NGN 241.89 known-answer
  vector, changed-content and bad-digest variants (digest constant pending
  hosted CI).
- `dotmac_sales.testing.accepted_quote_vectors` V2: a cross-product quote with
  opaque explicit refs on both lines, a lookup-ready subject, single-rate tax and
  non-zero discount shares on both lines, plus changed-content (stale and
  recomputed digest) and second-event variants. V1 is unchanged. V2's digest is
  a placeholder until hosted CI fills it.

This is not a bare successor allocation, package release or consumer adoption.
Git-hosted CI remains required.

## 0.1.0a1 — unreleased

- Product-first port of Sub's Pipeline, Stage, Lead and Quote behavior.
- Versioned, product-neutral `AcceptedQuoteHandoffV1` boundary.
- Exactly-once acceptance through the kernel ledger and transactional outbox.
- Tenant-only `sa` lineage with FORCEd RLS and database-enforced accepted-Quote
  immutability.

This version is not release evidence until all focused Postgres and repo gates pass.
