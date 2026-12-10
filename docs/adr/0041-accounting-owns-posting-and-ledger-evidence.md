# ADR-0041: Accounting owns posting and ledger evidence

- Status: Accepted
- Date: 2026-08-19
- Deciders: Michael
- Supersedes: none
- Related: ADR-0006 (product-first extraction), ADR-0014 (at-most-once),
  ADR-0024 (application/module independence), ADR-0030 (ERP general-ledger
  authority), ADR-0031 (sealed cutovers),
  `docs/inventories/accounting-payables-sources.md`

## Context

ERP has the only production chart, fiscal-period, journal, posting and reversal
implementation in the audited fleet. Other products produce operational
economic facts, but Sub explicitly refuses to become a shadow GL and the
in-progress fixed-asset candidate explicitly excludes the ledger.

Extracting only models would preserve the dangerous part of the aggregate:
callers could still decide balance, period admissibility, source replay and
ledger mutation independently. The unit of extraction must therefore include
the posting decision and its immutable evidence.

## Decision

### 1. One tenant-only accounting owner

`dotmac-accounting` owns the chart of accounts, fiscal years and periods,
accounting dimensions, journals and lines, the balanced-posting decision,
reversal journals, period close/reopen/lock transitions, and append-only posted
ledger evidence.

V1 is tenant-only. No control-plane consumer exists. A platform plane requires
a named adopter and a later ADR; it is never inferred from a missing tenant
column.

### 2. Producers submit facts; Accounting decides the consequence

A producer supplies a typed journal command with an opaque source owner,
document kind/id/version/fingerprint, business dates, currency, accounts,
amounts and dimension values. Accounting resolves only its own accounts,
periods and dimensions. It refuses inactive/non-posting accounts, invalid or
inactive dimension values, dates outside the named period, a closed/locked
period, one-sided-line violations, zero lines and any functional-currency
imbalance.

The source tuple is provenance, not authority. Accounting never reads the
producer's ORM, database or filesystem and never lets a producer insert ledger
rows directly.

### 3. Posting and reversal are atomic, idempotent and immutable

The kernel idempotency ledger owns replay and request-fingerprint conflict.
Journal state, ledger lines, immutable dimension snapshots and the idempotency
record commit in the caller's transaction. Services flush but never commit or
roll back.

A posted journal and its lines cannot be edited or deleted. A correction is a
new linked journal whose debit/credit sides are swapped and whose posting date
must resolve to an admissible period. The original becomes `REVERSED` as a
projection, but its posted ledger evidence remains unchanged. A reversal does
not recycle the original idempotency key.

### 4. Period authority is explicit

Periods move `FUTURE -> OPEN -> SOFT_CLOSED -> LOCKED`. A soft-closed period
may reopen only with an approval reference and reason; the reopen produces a
new token required by postings while `REOPENED`. Soft-closing clears that
token. `LOCKED` is irreversible.

The assembly supplies typed close-check evidence; Accounting verifies every
check passed and stores its fingerprint but does not own bank reconciliation,
tax filing, inventory or another domain's close prerequisite. Every transition
appends immutable period evidence. Fiscal years/periods are date-contained and
non-overlapping under locked tenant/year decision rows.

### 5. Dimensions are data, not columns

Dimension definitions and values are tenant-owned rows. Journal lines link to
zero or more values, at most one value per dimension. Posted evidence snapshots
the dimension code/value code in immutable rows. Adding a product dimension
does not alter the shared schema and no sibling module becomes an import.

### 6. Accounting is not every finance domain

Accounting does not own receivables, payables documents, purchase commitments,
supplier/customer identity, assets, inventory, tax calculation/filing, cash or
banking, payment execution, budgets, consolidation, exchange-rate sourcing,
statutory report presentation, numbering, approvals or provider I/O. Those
owners submit or consume typed facts through assemblies.

## Consequences

- ERP is the first adopter and retiring source. It shadows and seals a separate
  Accounting cutover before Payables publishes consequences to it.
- `dotmac-finance` remains a producer of fixed-asset accounting facts rather
  than a second journal owner.
- Posted ledger and period-event immutability is enforced by PostgreSQL grants
  and triggers, not comments or service convention alone.
- The package may be built and proven while its extraction state remains
  `audit-complete`; publication and authority transfer are later gates.

## Alternatives rejected

**Copy ERP GL wholesale.** It imports product services and owns commits in
places; it also hard-codes four dimensions and carries product reporting/cache
concerns. Behavior and parity port, coupling does not.

**Let each domain write balanced entries.** That creates multiple owners for
period admissibility, replay, immutability and reversal. A balanced payload is
an input assertion, not the posting decision.

**Merge Accounting and Payables.** Payables is a document/subledger owner and
Accounting is the statutory ledger owner. Combining them makes other producers
second-class branches and prevents either module being adopted independently.

## Amendment, 2026-08-24 — ERP adopts through governed opening state

ERP's first-adopter data path changes; Accounting's ownership boundary does
not. Dotmac ERP will be recomposed as a fresh installation and will not replay
the legacy journal, posted-ledger or posting-batch history into
`dotmac-accounting`.

The module becomes authoritative at one approved opening instant. ERP supplies
reviewed masters through typed module commands, Finance supplies a signed trial
balance and the subsidiary schedules supporting its controls, and Accounting
records one balanced opening chain through its normal journal lifecycle. Open
operational items are admitted by their own domain owners and must reconcile to
the relevant opening controls. Legacy ERP remains the read-only authority for
all earlier transactions.

This is not the rejected “copy ERP GL wholesale” alternative in a different
form. No legacy transaction row is copied, no full-history equality is claimed,
and no database restore is an admission mechanism. Behaviour parity is proved
from versioned accepted inputs on independently migrated clean databases.

ADR-0031's currently written sealing mechanism assumes the retiring and
replacement authorities can be observed, locked and switched in one database
transaction. A fresh ERP database cannot honestly make that claim across two
independent databases. The final production switch is therefore blocked until
an accepted cutover decision defines the cross-database write fence, final
evidence instant, failure recovery and traffic switch. This amendment does not
silently weaken that fleet invariant.

## Amendment, 2026-10-13 — freeze posted source ancestry

The `0.1.0a2` candidate adds `ac_0002_posted_content` to enforce the existing
immutable-posted-content decision for direct SQL as well as service callers.
The published root migration and v1 contracts retain their exact bytes.
Source line writes lock both OLD and NEW journals; dimension assignments first
lock both source lines and derive ancestry from those locked tuples. Parent
status locks serialize child edits with posting. Every visible parent must be
DRAFT, and missing/hidden ancestry is refused. Draft FK cascades alone may
continue after a parent has already been deleted by its guarded cascade.

The additive migration drains predecessor parent and child writers under a
bounded transaction-local lock timeout. Its downgrade refuses any non-DRAFT
journal or appended ledger/dimension evidence before restoring the historical
guard. Deadlocks caused by parent/child lock inversion abort safely and require
whole-transaction retry. The migration does not certify or repair historical
source content; immutable posted ledger snapshots remain authoritative. Fresh
and exact released-predecessor PostgreSQL canaries require hosted CI execution.
This source candidate allocates no publication, adoption or production change.

## Amendment, 2026-11-14 — governed void of orphan drafts

The same unreleased `0.1.0a2` adds `ac_0003_draft_void` and
`void_draft_journal`. A never-posted DRAFT journal (for example one orphaned by
a rejected maker-checker request) may be retired with a reason, a requester, a
distinct approver and an approval reference, recorded as an immutable
`JOURNAL_VOID` `period_events` row in the same transaction; the database refuses
the transition without that row or with any posting evidence. POSTED and
REVERSED journals are never voided: correction is reversal only. VOID journals
stay frozen and keep their source identity. Downgrade refuses once such rows
exist.

## Amendment, 2026-11-18 — governed account maintenance

`0.1.0a3` adds `ac_0004_account_maintenance`: `recode_account`,
`update_account_flags`, `retire_account` and `activate_account`, recorded in the
append-only `account_changes` history, with a database guard so an account's
`id` never changes and its code or flags change only with a history row of the
same transaction. A recode changes the current code only: posted ledger lines
keep the `account_code` they were posted under as history, and identity is the
account id. Retirement refuses a non-zero posted balance, draft journal lines,
active children and attested open subledger items. Downgrade refuses once
history exists. This source candidate allocates no publication, adoption or
production change.

## Amendment, 2026-12-07 — posting intake settings and closed periods

Proposed in this change and accepted on merge; approved by Michael 2026-12-07.
The full text is the 2026-12-07 amendment in ADR-0020. For Accounting:

- `dotmac-accounting` owns the posting intake schema
  `accounting.posting.consequence.v1`. Producers send account-free
  consequences; Accounting resolves accounts, period, date and numbering from
  posting-rule settings. Idempotency comes from the source identity of the fact,
  not from settings. § 2's typed journal command stays for other producers.
- Posting-rule changes are audited settings changes, with dual control optional
  and off by default.
- Accounting owns the effective-dated setting `output_tax_timing` (product
  default `at_issue`; a change applies only from the start of an unopened fiscal
  period; each document keeps the timing in force on its issue date). The R1
  review may revisit this owner. The VAT return follows the tax point, not the
  moved `posting_date`; this is reconciled with § 6 (tax filing), which remains
  outside Accounting's posting.
- § 4 is unchanged for `REOPENED` tokens. When the business date's period is
  soft-closed, locked, or an adjustment period, `next_open_period` (default)
  keeps `entry_date` as the original business date and sets `posting_date` to the
  first date of the next OPEN period (adjustment periods excluded). Under `hold`,
  a soft-closed period waits and a LOCKED period still moves to the next open
  period.

## Amendment, 2026-12-09 — posting-intake contract (GAP-7 A1)

`0.1.0a4` adds the contract half of the intake and no engine:
`PostingConsequenceV1` with its canonical digest and published JSON schema
(`SCHEMA_DIGEST_V1`), the `PostingIntake` Protocol, a role-catalogue registry
(producer catalogues are registered data, never imported code), the
`accounting.posting.*` setting declarations with fail-closed defaults, the
governed `save_posting_rules`, `schedule_output_tax_timing` and
`withdraw_output_tax_timing` commands, a producer conformance kit, and
`ac_0005_posting_intake` (`posting_intake_rows`, `posting_intake_windows`:
no DELETE, a column-limited UPDATE grant, terminal states terminal, evidence
immutable; a reconciled window may only move to mismatch; `posted` binds the
source fingerprint). The posting-intake dispositions are post, no_posting
(no lines) and a policy-neutral opening that the intake applies under
`opening_items`. The kernel floor rises to `0.1.0a105` for `resolve_strict`. A
posted financial record is corrected by a reversal consequence, never edited or
removed. The receive, retry, preview and window behaviour is A2. This source
candidate allocates no publication, adoption or production change.
