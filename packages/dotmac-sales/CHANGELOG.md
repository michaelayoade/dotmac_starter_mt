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
  a negative discount or tax residue. Totals and HALF_UP rounding are unchanged.
- Parser: after digest verification it refuses `invalid_currency`,
  `non_contiguous_line_positions`, `negative_amount` and `line_total_mismatch`.
  `InvalidAcceptedQuotePayload.reason` carries the token.
- `dotmac_sales.testing.accepted_quote_vectors`: NGN 241.89 known-answer
  vector, changed-content and bad-digest variants (digest constant pending
  hosted CI).

This is not a bare successor allocation, package release or consumer adoption.
Git-hosted CI remains required.

## 0.1.0a1 — unreleased

- Product-first port of Sub's Pipeline, Stage, Lead and Quote behavior.
- Versioned, product-neutral `AcceptedQuoteHandoffV1` boundary.
- Exactly-once acceptance through the kernel ledger and transactional outbox.
- Tenant-only `sa` lineage with FORCEd RLS and database-enforced accepted-Quote
  immutability.

This version is not release evidence until all focused Postgres and repo gates pass.
