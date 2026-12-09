# Changelog — dotmac-accounting

## 0.1.0a4 — unreleased candidate

GAP-7 A1: the posting-intake CONTRACT. No intake engine (A2), no publication.

- Add `posting_contract`: `PostingConsequenceV1` (frozen, strict wire parse,
  unknown fields refused), canonical SHA-256 digest (UTC microsecond instants,
  keys sorted by name, JSON with sorted keys and compact separators), the
  published JSON Schema (draft 2020-12) and its pinned `SCHEMA_DIGEST_V1`
  (`2b4fee29a0fb67b175537c9bd21d7f878eb554ae6b9e5648a50ddf0b737978aa`), and the
  `PostingIntake` Protocol with `IntakeResult`, `PreviewJournal` and states.
- Add `posting_catalogue`: role catalogue as data, validated registry.
- Add `posting_settings`: `accounting.posting` domain declarations with
  fail-closed defaults, registered by the adopting assembly (not at import).
- Add `posting_config`: `save_posting_rules`, `schedule_output_tax_timing`,
  `withdraw_output_tax_timing` with database-aware validators (role, account
  active/postable/class, wildcard, tax code via the `TaxKeyDirectory` port,
  timing/mapping agreement, deferred-balance guard, future-period-start rule).
- Add `posting_conformance`: pin check, golden vectors with pinned digests,
  broken vectors, payload checks against a producer catalogue.
- Add `ac_0005_posting_intake`: `posting_intake_rows`, `posting_intake_windows`.
  No DELETE; the runtime role gets INSERT and a column-limited UPDATE; evidence
  columns are immutable; `posted`, `no_posting` and `refused` are terminal; a
  row becomes `posted` only against its own POSTED/REVERSED journal. Downgrade
  refuses once any row exists.
- Raise the kernel floor to `>=0.1.0a105` (`resolve_strict`).

## 0.1.0a3 — unreleased candidate

- Add `ac_0004_account_maintenance`: the append-only `account_changes` history
  and a database guard on `accounts`. The account `id` and `tenant_id` never
  change; `code`, `kind`, `posting_allowed` and `is_active` change only together
  with a matching history row written in the same transaction (the row is
  stamped with the database transaction id).
- Add governed, idempotent (`execute_once`) commands `recode_account`,
  `update_account_flags`, `retire_account` and `activate_account`
  (`RecodeAccount`, `UpdateAccountFlags`, `RetireAccount`, `ActivateAccount`),
  each recording reason, actor and the full before/after snapshot.
- `recode_account`: new code unique per tenant and, when the caller supplies the
  tenant chart-policy pattern, matching it completely. Posted ledger lines keep
  the `account_code` they were posted under (history); the account is
  identified by `account_id`, which never changes.
- `retire_account` refuses a non-zero posted balance, any draft journal line,
  an active child account, and a positive caller-attested count of open
  subledger items (accounting cannot see sibling modules); it sets the account
  inactive and non-posting. `activate_account` reverses it, posting stays off
  unless requested for a posting account.
- The guard also refuses any change to `category_id`, `normal_balance`,
  `parent_id` and `currency_code`; `update_account_flags` refuses moving a
  posted-to account away from POSTING. Callers must always pass the pinned
  numeric `code_pattern` to `recode_account`.
- Downgrade of ac_0004 refuses once any history row exists.

## 0.1.0a2 — unreleased candidate

- Add `ac_0002_posted_content` without changing the published root migration.
- Freeze both OLD and NEW journal ancestry for source lines and dimension
  assignments, including reparenting; serialize content writes with posting.
- Preserve draft editing and FK cascades. Missing or hidden ancestry refuses
  ordinary writes; nested cascade deletion relies on the parent's draft guard.
- Bound migration lock acquisition, drain predecessor writers, and refuse
  downgrade while non-draft journals or appended ledger evidence exist.
- Add `ac_0003_draft_void` and `void_draft_journal`/`VoidDraftJournal`: a
  governed, idempotent retirement of a never-posted DRAFT journal (reason,
  requester, a distinct approver, approval reference) that appends an immutable
  `JOURNAL_VOID` period event in the same transaction. The database refuses
  DRAFT->VOID without that event and refuses any posting evidence; posted or
  reversed journals can never be voided (reverse only). VOID content stays
  frozen. Downgrade refuses once a voided journal or void event exists (the
  pa_0003/pa_0004 policy). No new tables.
- Fix the creator helpers (`create_account_category`, `create_account`,
  `create_fiscal_year`, `create_fiscal_period`, `create_dimension`,
  `create_dimension_value`) to use the kernel's public `dotmac_kernel.transactions.conflict_savepoint`
  instead of importing `dotmac_kernel.db`, whose
  reference runtime fails inside a composed app ("Could not parse SQLAlchemy
  URL"). Raise the kernel floor from `>=0.1.0a85` to `>=0.1.0a98`, the first kernel
  carrying the public `dotmac_kernel.transactions` (ERP pins a107).
- A void is allowed in any period status (it has no ledger effect), including
  a LOCKED period, so Finance can retire legacy drafts without reopening.
- Add real PostgreSQL canaries for fresh and exact released-predecessor schemas,
  role/RLS enforcement, reversal parity, observed lock races and safe retry.
  Hosted CI evidence is required before acceptance.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `20d24703` by release run
`32477996764`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Product-first tenant accounting owner extracted from ERP behavior.
- Chart, fiscal-period, dimension, journal, balanced posting, reversal and
  immutable ledger/period evidence contracts.
- Independent `ac` migration lineage in `mod_accounting` with forced RLS.
