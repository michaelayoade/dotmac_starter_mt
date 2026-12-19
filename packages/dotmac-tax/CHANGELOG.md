# Changelog — dotmac-tax

## 0.1.0a8 — source preparation, unpublished

- Add tx_0006: two append-only evidence tables, `historical_tax_transactions`
  (one row per source tax row) and `historical_tax_filings` (one row per source
  return, plus one row for each period that has no return). Forced RLS; the
  application role holds SELECT only (no INSERT, UPDATE, DELETE or TRUNCATE; any
  wider default is revoked first) and every UPDATE, DELETE and TRUNCATE is refused
  for every role, the owner included, by `protect_tax_evidence`.
  Rows enter through the migration/import role only. No SECURITY DEFINER
  function, no PUBLIC grant, no link to any journal table. Downgrade locks both
  tables and the tables they reference before it looks, then refuses when any row
  exists, so an import still open is seen rather than destroyed.
- History is evidence only: nothing posts to a ledger or touches a live tax
  position. `recognition_basis_code` is stored exactly as the source wrote it.
  Direction is stored as given: the importer, not the database, derives
  withholding direction from the source document type and never from an amount
  sign; negative amounts are accepted. `return_kind_code` is empty or matches
  `^[a-z0-9]+(_[a-z0-9]+)*$` (database check). A filing with totals may have no
  box values; when present they are a JSON object. A filing never amends itself, and
  an amended filing must already exist, so an importer inserts the original
  first.
- Add read-only `list_historical_tax_transactions`, `summarize_historical_tax`,
  `list_historical_tax_filings` and `read_historical_counterparty_tax_number`.
  Tax numbers are masked (last four characters; nothing when shorter than
  eight); names appear only in the detail list, never in the summary. There is no
  create function.
- Kernel floor stays `0.1.0a98`. Published tx_0001 to tx_0005 are unchanged. a8 is
  not to be published until the late-return step lands.

## 0.1.0a7 — source preparation, unpublished

- Add V2 commercial source facts and prior sealed result references. Tax policy
  selects all prior components or explicit code identities from exactly one
  complete result matching its authored fact signature.
- Reuse the selector and calculator for `source_plus_dependency_tax`; preserve
  original source and separate-purpose own tax totals, policy and exact prior
  component snapshots under an independent `rv2:` result seal.
- Add additive tx_0005 dependency membership with tenant composite foreign keys,
  forced RLS, parent locks, append-only evidence and populated downgrade refusal.
  V1 APIs refuse dependency policy and V2 evidence. V1 fingerprint bytes remain
  unchanged.
- Add V2 flush-only rule authoring, supersession, bounded history and advisory
  preview. External dependencies combined with local compounding or inclusive
  taxation are explicitly unsupported.
- Add exact tenant-scoped get_tax_determination_set_v2 for sealed historical
  dependency selection, with no mutable policy admission or autoflush.
- Includes the complete a5/a6 source allocations. Hosted CI, direct published
  a4 predecessor migration qualification and verified a7 publication precede adoption.


## 0.1.0a6 — unpublished source allocation, superseded by a7

- Add typed `ensure_tax_*_in_transaction` APIs for authority, jurisdiction,
  code and immutable rule authoring under an adopter's transaction owner.
  Reuse Tax validation and exact replay; never complete an internal savepoint.
- Refresh current catalog state, preserve caller autoflush configuration, and
  require whole-owner rollback/retry after unique insert contention. Preserve
  the existing public ensure/create/publish APIs and their savepoint behavior.
- Add owner-event sensitivity, rollback, tenant and competing-author canary
  source. No schema change or Sub policy UI adoption is implied.

## 0.1.0a5 — unpublished source allocation, included in a7

- Append evidenced effective-dated rule supersessions with exact source replay
  and tenant/code author serialization; keep sealed financial facts unchanged.
- Add tenant-isolated append-only tx_0004 edges; seal rule/band membership in
  the creating transaction and refuse downgrade with any rule or edge evidence.
- Require a policy write fence: old a4 binaries cannot publish after tx_0004.
- Expose distinct advisory preview through the shared calculation path.
- Add bounded policy listing and rule history for UI consumers.

## 0.1.0a4 — released

### Added

- Immutable, ORM-free V1 read contracts for authorities, jurisdictions, tax
  codes, effective rule versions with ordered progressive bands, and evidenced
  subject classifications.
- Public natural-key lookup functions for policy adoption without importing
  module models.
- Idempotent `ensure_*` policy functions. An exact existing command replays
  before mutable parent-state and new-publication validation; reusing the same
  natural identity with different current content fails closed.
- Exact fixed-money reads: persisted values that exceed the jurisdiction
  currency's minor units are refused rather than rounded into new evidence.

### Compatibility

- Existing create/publish functions retain their create-only behavior and ORM
  return values. Adopters opt into the new read/ensure surface explicitly.
- No schema or migration changes are included.

## 0.1.0a3 — 2026-08-25

Published, installed back from the private index, registered and tagged from
exact protected-main revision `531f7f8c37ce2fdf41ecbf2f9a7a9940264a18f9`
by release run `32898397980`. Publication moved no product authority.

### Added

- Published ORM-free `TaxDeterminationSetV1`, `TaxDeterminationComponentV1`
  and `TaxDeterminationLineV1` read contracts. They retain the determination
  fingerprint, ordered rule/classification evidence, progressive-band lines,
  exact kernel `Money`, and explicit zero-rated, exempt and out-of-scope
  components.
- `TaxDeterminationSetV1.reportable_zero_components`, so an all-zero legal
  determination remains a typed reporting outcome rather than an accounting
  error.
- Fail-closed read-contract validation for component membership, exact
  currencies, recovery and line/component totals, strict ordering, inclusive
  arithmetic, finite rates, aware determination timestamps, and explicit zero
  treatments.
- Persisted `rv1:<sha256>` result-content seals covering the complete
  normalized set, component and progressive-line evidence, including row and
  membership identities. Every projection, replay and statutory aggregation
  verifies the seal and every duplicated component field against its enclosing
  set; reports refuse legacy standalone evidence rather than summing around the
  boundary.
- Additive `tx_0003_result_fingerprint` migration. Immutable a2 determination
  sets remain unchanged with a `NULL` seal and are refused by a3 readers. New
  results have one transaction-local `building` phase: child insertion closes
  at the single content-preserving transition to `sealed`, a deferred trigger
  refuses commit before that transition, and the app role receives UPDATE only
  on the two seal columns. No historical fingerprint is invented.

### Compatibility

- `determine_tax_set` now returns `TaxDeterminationSetV1` instead of exposing a
  SQLAlchemy `TaxDeterminationSet`. Its `id` compatibility property preserves
  row identity, while monetary attributes intentionally change from bare
  `Decimal` values to exact `Money`. This is an alpha contract change.
- The legacy single-component `determine_tax` API continues to return its a1
  ORM result. ERP is the first read-contract consumer and deletes its temporary
  `ApplyTaxDeterminationSetV1` mirror in the same change that pins a3.
- Both determination entry points reject naïve input timestamps and conflicting
  simultaneous legacy/set owners. Persisted naïve timestamps are refused, not
  silently relabelled as UTC.

## 0.1.0a2 — 2026-08-24

Published, installed back from the private index, registered and tagged from
exact protected-main revision `bd8d2262c26f62041cc22a813916066b9af85c7f`
by release run `32734134160`. Publication moved no product authority.

### Added

- One immutable determination set per source fact, containing an ordered
  component for every applicable tax code. This permits VAT, levies,
  withholding and tenant-defined taxes to compose without product fields.
- Explicit calculation sequence and `source_amount` / `source_plus_prior_tax`
  bases for deterministic compound taxes.
- Tax-specific, effective-dated party, supply and place classifications with
  approval, evidence and source-version provenance; versions are contiguous
  append-only overrides and the selected row is snapshotted on each component.
- Distinct `standard_rated`, `zero_rated`, `exempt` and `out_of_scope`
  treatments; zero amount no longer erases the legal reason.
- Fail-closed category selection per configured tax code and fact signature;
  custom taxes require explicit exempt or out-of-scope rules instead of being
  silently omitted.
- Additive `tx_0002_multi_tax` migration. Released `tx_0001_tax` remains
  byte-identical to `dotmac-tax-v0.1.0a1`.
- Python `>=3.11,<3.14` compatibility, aligned with the kernel and the ERP
  first-adopter runtime; the package uses no Python-3.12-only surface.

### Compatibility

- `determine_tax` remains the single-component API and replays legacy a1
  determinations. Callers that can receive stacked taxes use
  `determine_tax_set`.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32480725191`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

### Added

- Configurable authorities, jurisdictions, codes, effective rules, flat/fixed/
  progressive calculations, and recoverability evidence.
- Source-versioned determinations and immutable determination lines.
- Configurable statutory report definitions/boxes, filing obligations and
  versioned report snapshots.
- Prepare, approve, file, accept/reject, and amend return lifecycle with an
  append-only event trail and separation of duties.
- Fourteen directly tenant-scoped tables with forced RLS and PostgreSQL
  isolation canaries.

### Deliberate exclusions

- No country authority enum, statutory rate, due-day constant, government
  portal client, invoice/order/payroll query, GL foreign key, or journal writer.
