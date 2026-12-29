# Changelog — dotmac-media-observations

## Unreleased (28 December 2026)

- Removed: the media reconciliation record definition and its two rights are gone
  (left over). `reconcile_projections`, the rebuild of the projections, stays. The table, its rows and its upgrade steps stay.

## 0.2.0a1 — unreleased

- Replace domain computation with a private batched Rust extension behind the existing Python API.
- Ship a platform-specific CPython wheel and a complete locked native source archive.
- Keep authorization, persistence, transactions and audit with their existing Python owners.


## 0.1.0a1 — 2026-08-20

Published, registry-verified and tagged from exact protected-main revision
`8f99413` by release run `32346834449` against `dotmac-kernel 0.1.0a81`.

### Added

- Tenant-only immutable node/metric declarations, observation envelopes,
  transport receipt provenance, entity/hierarchy facts, canonical metric
  periods and exactly typed metric facts.
- Exact replay, changed-fingerprint conflict and append-only provider
  restatement semantics.
- Deterministic current entity, hierarchy and period-metric projections with
  orphan/cycle and projection drift reporting.
- Exact money with currency, minor-unit scale and integer minor-unit
  provenance; integral counts; decimal duration/ratio separation.
- Reconciliation preview/apply evidence and normalized analytics facts that
  label provider conversion claims without assigning attribution.
- Complete read/emission provenance with fingerprint, correction ancestry and
  timestamped transport receipts; kind-matched analytics payloads preserve full
  normalized entity, hierarchy and metric content.
- Typed invalid/unsupported/conflict rejection reports, strict receipt replay
  conflicts and lossless exact-Decimal configuration-state round trips.
- Pre-persistence signed-64-bit and `NUMERIC(38,18)` bounds so normalized metric
  values are refused instead of being rounded or overflowing in storage.
- Provider-free normalized-observation conformance kit.
- Explicit normalized-observation SPI V1 with fail-closed producer version
  checks and conformance evidence carrying observation ids, fingerprints and
  immutable normalized facts with receipt provenance.

### Fixed

- Every public recording path now validates that a restatement retains its
  installation, source system and entity, hierarchy-child or metric-period
  subject; callers cannot bypass that boundary by setting the link directly.
- Reused observation identities report changed-fingerprint conflicts before
  changed content is interpreted against the declaration registry.
- Period-metric read windows refuse naive or reversed instants under the same
  aware `[start,end)` contract as stored metric periods.
- Aggregate entity properties refuse singular and plural person/audience keys,
  local Lead/opportunity/Party/customer/subscriber/Quote/Order identifiers,
  attribution claims and authoritative revenue labels at the typed boundary.
- The package architecture guard now allowlists domain imports and detects
  planted provider SDKs, network clients, embedded endpoints and
  provider-specific source conditionals.
