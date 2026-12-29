# Changelog — dotmac-tax

## Withheld tax of money that left early (unreleased, not tested)

- `count_charged_again` and `count_again` take `was_unpaid`: tax worked out for a
  planned day and taken out on that same day, because the payment wasn't made, may
  count on an earlier day. Credit notes and refunds keep the rule.

## Two taxes of a sender that are one here (unreleased, not tested)

- D-2365: figures of one daily total that are the same tax, day, side, treatment and
  rate here are added up before the register takes them. The second one was taken
  for a repetition and left out of the return, while the ledger had both.

## Left-out records are not read as nothing (unreleased, not tested)

- With Payments here and no reader of its open references, nothing is paid or
  recorded by hand. **Narrowing.**
- D-1970: released without Payments while the database keeps it, tax is not
  recorded by hand and no open amount is offered. **Narrowing.**

## Tax returns open where Payments is off (unreleased, not tested)

- Where Payments is switched off and was never used, the list and page of tax
  returns open and the amount is left empty; a press is judged as before.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of tax returns failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Paying a return (unreleased, not tested)

- D-1958: where Payments is switched off and never held anything, a tax payment
  can be recorded (it asked to switch Payments on). Used and off still refuses.
- D-1959: the bank account is required (an empty choice ended in an error page).

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## After the money reading of the company's day (unreleased, not tested)

- The open filing periods are asked of the database's day again: the condition
  is written into `still_depends()`, which has no company (a value in it stopped
  every upgrade).

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _all, make_return,
  open_periods_job, open_work.py. In a company ahead of world time, between
  midnight and one o'clock: a date of today is taken where it was refused as
  later than today (wider), and what ended yesterday counts as ended
  (narrower). Stored moments and days already stored stay as they are.
- D-1875: a half is rounded up, by the kernel's one rule, in: _fixed_decimal.
  Only new figures; none already agreed, stored or posted changes.

## A refusal says its sentence, a fault says nothing (unreleased, not tested)

D-1355: `Refused` and `RefusedConflict` carry the words a person reads. A bare
`TaxRuleViolation` or `TaxConflict` is a fault ("fault: ..."), and no program
error's text reaches a form.

## `withheld_from_us_seen` at the front door (unreleased, not tested)

- Who keeps tax back, and between which days.

## Held purchase tax (unreleased, not tested)

- Filing compares released VAT with the report's own lines, not with moments (D-1293).
- `hold_periods`: a save that books and then claims tax holds the filing periods first, so it and a filing can't stop each other (D-1290).
- `held_unfiled_day`, `charged_standing`, `ChargedTax.rate_day` and `accepted`; filing counts released tax that arrived after the report; the setting "When held purchase tax is claimed" is gone (D-1107).

## A refusal says its sentence, a fault says nothing (unreleased, not tested)

D-1355: `Refused` and `RefusedConflict` carry the words a person reads. A bare
`TaxRuleViolation` or `TaxConflict` is a fault ("fault: ..."), and no program
error's text reaches a form.


## Money of a month, repairs (unreleased)

- Late VAT sent and filed at once is declared once; the hand-over day leaves no period without a filer, and own VAT in no return is listed (D-896, D-897; not tested).

## Unreleased: taking back that can be undone (not tested)

- Replaced files of a tax return say they are held, so no keeping time removes
  them (D-1076; not tested).
- One application files the return: settings 'returns filed here' and 'handed over from'; VAT of another application's sales is put in the register and counts in the return, a taking back included (D-606; tx_0015; not tested).
- One application files the return: settings 'returns filed here' and 'handed over from'; VAT of another application's sales is put in the register and counts in the return, a taking back included (D-606; tx_0015; not tested).
- Replaced files of a tax return say they are held, so no keeping time removes
  them (D-1076; not tested).
- `take_back_charged(once_ref=)` can be undone with `count_charged_again`; `first_unfiled_day`.

## Unreleased

- A list "Assets for tax by year": the yearly figures whoever keeps assets gives at `tax.asset_years` (not tested).
- What is still open also counts tax charged that no filing period holds. (not tested)
- Says what of it is still open (not tested).
- Filing with a day in a closed month books the clearing entry in the first open one (P1; not tested).
- The hand-over day gives each period one filer: before it the application that sends the VAT, from it on the one with the books; it is needed to hand over, and VAT typed after a period is filed is sent (D-841). A return is not filed once VAT of its period has arrived after its report was made (D-843). Not tested.
- Filing with a day in a closed month books the clearing entry in the first open one (P1; not tested).
- A kept-back treatment writes the classification Billing counts by, refuses a tax with rates for one category only, and doesn't count without its proof (D-675, D-676; not tested).
- A customer's tax treatment can say a tax they keep back, from a day to a day; invoices then expect it (tx_0017; not tested).
- What is still open also counts tax charged that no filing period holds. (not tested)
- Says what of it is still open (not tested).
- Filing with a day in a closed month books the clearing entry in the first open one (P1; not tested).
- "File" asks the day the return was filed. (not tested)
- A correction of a filed return put back to draft is made anew; using a layout again says that it opens its periods (not tested).
- Says which ledger accounts it names, so accounting doesn't move or retire one in use (not tested).
- A return layout is retired and brought back; an approval is taken back, and a prepared return goes back to draft, until it is filed. (not tested)
- Records say how they end; prepare, approve and reject say what undoes them. (not tested)
- Records only its own commands write are now defined (no pages, forms, files or new rights; no change history) (not tested).
- A tax is switched off on its page from a last day; one a category still carries after that day is refused with the names, also where the last day is typed on the form (not tested).
- A correction of a filed return put back to draft is made anew; using a layout again says that it opens its periods (not tested).
- Says which ledger accounts it names, so accounting doesn't move or retire one in use (not tested).
- A return layout is retired and brought back; an approval is taken back, and a prepared return goes back to draft, until it is filed. (not tested)
- A return layout can be retired and used again (not tested).
- Late tax is shown as open only for a box that takes its side (not tested).
- Tax that comes in late for a period of a retired layout goes in the next return of a layout that holds the same tax (not tested).
- Tax of a filed period that no return holds yet keeps the module in (not tested).
- The last part taken back takes what rounding left, not tax the document
  doesn't say (not tested).
- Tax charged to us is taken back in part by a supplier's credit (`take_back_charged_part`, `count_charged_again`); taking back a whole line takes what is left.
- The amount a supplier's tax may exceed its rate is a plain amount; held tax
  says it is as of today and in no return yet (not tested).
- The tax register page shows purchase tax held on a deferral account in its own
  column, bill by bill, outside the return and the tax total (`tax.held_purchase_tax`,
  answered by the module that keeps the bills). `tax.charged_over` is a typed
  value on the settings page, not a switch (not tested).
- Records say how they end and actions what undoes them (not tested).
- Tax charged to us (`tx_0012`): `record_charged`, `take_back_charged`,
  `deductible`, and `take_back_sale` for a void or credit note (`count_again` where a credit note
  is voided); only the part that may be deducted is registered. A box of a
  return may count one side (sales or purchases) or be worked out from the
  boxes above it. Setting `tax.charged_over` (1.00) (not tested).
- A fiscal position not in use is refused; "No tax" is a tick of its own and
  mixed fields are refused (not tested).
- A superseded return's files are kept like a filed one's (not tested).
- Fiscal positions: records of which tax or account a kind of partner takes
  instead (`tx_0011`; rights `tax.position.read` / `.change`), offered to
  billing and payables; used once they declare the point (not tested).
- Tax payments are closed by the database too (`tx_0010`; not tested).
- Forms for authorities, jurisdictions, tax codes and rates, and buttons on a
  return (prepare, approve, file, accepted, rejected, make again), each by the
  service's function. New rights `tax.return.approve` and `tax.return.file`.
- Authorities, jurisdictions, tax codes, rates and returns are defined on their
  tables (read pages, no forms), with a report of tax withheld from us.
- A tax code may have a last day (`end_tax_code`); a document takes the rate of
  its own date, so a back-dated one is still right.
- Each tax of each determination is filed in exactly one return. After filing,
  only a rejected return is made again; anything dated in a filed period and not
  filed goes in the next return.
- Approval before filing is a setting, off.
- A tax whose rate has ended, with none after it, is refused instead of being
  left out beside another tax.
- Tax withheld from us is a direction of its own (`withheld_from_us`, step
  tx_0006): in no return, listed by `list_withheld_from_us`.
- Approving a return you prepared is allowed unless a setting says otherwise;
  the module now requires `tenant_settings.v1`.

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
