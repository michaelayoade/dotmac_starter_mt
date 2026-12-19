# Changelog — dotmac-accounting

## 0.1.0a4 — unreleased candidate

GAP-7 A1: the posting-intake CONTRACT. No intake engine (A2), no publication.

- Add `posting_contract`: `PostingConsequenceV1` (frozen, strict wire parse,
  unknown fields refused), canonical SHA-256 digest (UTC microsecond instants,
  keys sorted by name, JSON with sorted keys and compact separators), the
  published JSON Schema (draft 2020-12) and its pinned `SCHEMA_DIGEST_V1`
  (`7b7c31ba7752db9a68fac59fed618a58d2efda1cbbea89d426189d5b556fdcf0`), and the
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
  row becomes `posted` only against its own POSTED/REVERSED journal (A2 adds one
  arm: an exact-negation row posts against the reversal journal of the identity
  it names). Downgrade
  refuses once any row exists.
- Raise the kernel floor to `>=0.1.0a111`: `resolve_strict` needs a105, and the
  posting intake's `ModuleManifest.jobs` / `dotmac_kernel.jobs.JobSpec` first
  ship in published a111. Release run 49815856670 refused a4 at candidate
  qualification against the a105 floor; nothing was published.
- R1 review fix-up (PR #1225): `amount` is an integer within +/-(2**53 - 1) and
  never zero; `no_posting` carries no lines; the policy-neutral `opening`
  disposition (non-empty clearing-form lines plus an `opening` object, applied by
  the intake under the `opening_items` setting) replaces `opening_carried`; the
  digest is defined as RFC 8785 JCS and `sequence` has a stated comparison rule.
  The rule map is namespaced by key name; catalogue constraints (shared tax-phase
  mapping keys, mandatory `document_issued_on`, wire-valid names);
  `output_tax_timing` never inherits; `validate_payload` never raises and never
  echoes caller field names; `withdraw_output_tax_timing` accepts replacement
  rules; `set_output_tax_timing_baseline` initialises the timing list while the
  tenant has no intake row. ac_0005: `posted` also binds `source_fingerprint`; a
  reconciled window may move to `mismatch`; refusal codes `role_key_mismatch`,
  `negation_mismatch`, `currency_inconsistent`; the downgrade probe runs with
  row security off. R1b: the opening seal leaves the message (`opening = {window_ref,
  admission}`; `OpeningSealSummary` + `record_opening_seal`; waiting reason
  `opening_seal_pending`); a reconciled window moves to `mismatch` on a producer-side
  change too. R1b section 10: `OpeningAdmission.held_release`, `OpeningSealSummary.held_partition_keys`,
  an empty-line exact negation for a `post` that reverses an unprojected predecessor,
  refusal `predecessor_unposted`. `rules_dual_control` is dropped until its mechanism exists.

GAP-7 A2 (same 0.1.0a4): the posting-intake ENGINE. No tag, no publication.

- Add `posting_engine`: `receive` (exactly once per source identity; same
  identity with another digest is a recorded conflict), `retry_due`, `preview`
  (no writes), `intake_status`, `reconcile_window`, `record_opening_seal`,
  `post_in_reopened_period`, and `PostingEngine` (the `PostingIntake` Protocol).
  Ordering per partition by `sequence`; opening items (`carried`/`clearing`,
  seal reconciliation, `held_release`); output-VAT timing per issue date with
  at-issue netting (`transfer_suppressed`); closed-period policy; exact negation
  through `reverse_journal`, including the empty-line form; a v2-posted journal
  under the identical identity is adopted, never re-posted.
- Add `posting_windows`: UTC-day windows with a chained digest (`chain_digest`
  is the producer's reference), reopening on both sides, and the built-in close
  guard: `soft_close_period` and `lock_period` refuse `posting_intake_incomplete`.
- Add `posting_enable`: `set_posting_enabled` (enable guard:
  `source_before_projection_floor` only when an unprojected fact is neither
  seal-covered nor journaled under its identical identity), and
  `set_frozen_posting_setting` (`posting_timezone`, `opening_items`,
  `history_floor`, `functional_currency` frozen after the first intake row).
  The baseline command refuses while any owner is enabled.
- Add `posting_health` (assembly-bound `PostingHealthSink`; observations
  `posting_intake_refused`, `posting_intake_conflict`, `posting_payload_rejected`,
  `posting_window_mismatch`, `posting_opening_seal_mismatch`,
  `posting_fx_unsupported`, `posting_waiting_stale`, `posting_summary_invalid`,
  `posting_row_error`) and `posting_jobs` (JobSpecs
  `posting_intake.retry` every 60 s and `posting_intake.rescan_windows` every
  300 s, `concurrency='single'`, on the manifest).
- Add the `functional_currency` setting (default empty, fail closed).
- R2 fix-up: each row, seal pull and day pull runs in its own savepoint (one bad
  row never stalls the tenant; `posting_row_error`); seal and window counting is
  SQL-first with indexed `opening_window_ref`/`opening_admission` columns, and
  arrival lag is `open`, alarming only when stale; a reversal that arrives before
  its (projected) predecessor waits; enable writes the resolved zone into
  `posting_timezone` and stored rows keep their business date (no display-zone
  fallback); frozen settings are refused while any owner is enabled; disabled
  owners are filtered in SQL and gated on every evaluation path; the jobs are an
  OK no-op when the intake is not adopted or not in use; rescan is round-robin
  and fair across owners; a foreign DRAFT with other lines or a VOID journal under
  an identity is a conflict; the runtime requires a health sink;
  `post_in_reopened_period` is a governed, idempotent command. A producer's
  `document_kind` must be at most 80 characters (the journal source identity
  limit; billing uses `accounting_fact`).
- ac_0005 (additive, unreleased): `posting_opening_seals`,
  `posting_intake_conflicts` (append-only), and the `posted` guard accepts an
  exact-negation row against the reversal journal of the identity it names.
- Contract unchanged: `posting_contract.py`, `SCHEMA_DIGEST_V1` and the goldens
  are exactly as A1 froze them; summaries read through a port or pushed are
  validated (`coerce_seal_summary`, `coerce_window_summary`) and chained with
  A1's `sequence_ordered` and `summary_chain_digest`; a duplicate `sequence` in a
  summary's item set is a mismatch.

- Fixed: `create_fiscal_year` (since a1) and the posting configuration commands
  (enable, frozen settings, the timing baseline, rules) failed as `app_user`,
  because a row lock on `public.tenants` needs UPDATE privilege that the kernel
  grants only to `platform_api`. They now take a transaction-scoped tenant
  advisory lock (`pg_advisory_xact_lock` on a module-namespaced key; a no-op off
  PostgreSQL): exclusive for configuration commands, shared for intake delivery
  (`receive`), so deliveries never block each other but wait for, and are blocked
  by, a configuration change. No grant, migration or contract change. No a3
  caller was affected (ERP v2 loads fiscal years through the owner-run importer).
- Pre-a4 follow-up (version-neutral): a PostgreSQL end-to-end canary of the
  engine as a non-owner role under FORCE RLS (`tests/test_accounting_posting_engine_postgres.py`);
  `ac_0005` (unreleased) gains a partial unique index so two rows can never bind
  the same posted journal and a seal INSERT must be created `open` with an empty
  intake side; the enable guard checks unprojected facts in set-based chunks; the
  enable-time zone freeze accepts only an EXPLICIT tenant display zone (a
  deployment seeds `posting_timezone` with `SetFrozenPostingSetting`; the
  settings-admin default is never frozen silently); `intake_digest` is documented
  as the chain at the last equal-count check.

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
