# dotmac-accounting

`dotmac-accounting` owns a tenant's chart of accounts, fiscal years and
periods, open accounting dimensions, balanced journal posting, reversal and
immutable ledger/period evidence.

It is not a receivables, payables, tax, asset, inventory, banking, payment,
numbering or approval owner. Those domains submit typed facts through the
adopting assembly. The package is tenant-only, owns `mod_accounting` through
the independent `ac` lineage, and joins the caller's transaction without
commit or rollback.

See `EXTRACTION.toml`, ADR-0041 and
`docs/inventories/accounting-payables-sources.md` for the product-first
boundary.

Candidate `0.1.0a2` adds `ac_0002_posted_content` after the unchanged published
`ac_0001_accounting` migration. Source line and dimension writes lock their
OLD and NEW ancestry; only draft ancestry is authorable. A dimension resolves
its journal through a locked source line, so concurrent line reparenting cannot
move the authorization check to stale ancestry. The caller owns the transaction.

`ac_0004_account_maintenance` adds governed account maintenance: `recode_account`,
`update_account_flags`, `retire_account` and `activate_account`, each idempotent,
audited with reason and actor in the append-only `account_changes` history, and
enforced by a database guard (the account `id` never changes; code and flags
change only with a matching history row of the same transaction). Posted ledger
lines keep the `account_code` they were posted under; reports follow the
account by `account_id` and show its current code. Callers must always pass the tenant's pinned numeric `code_pattern` to `recode_account`; accounting has no chart-policy store and the pattern is optional only in the type. The guard also refuses any change to `category_id`, `normal_balance`, `parent_id` and `currency_code`, and a kind change away from POSTING is refused once the account has posted ledger lines. Retirement refuses a balance,
a draft journal line, an active child or attested open subledger items.

## Posting-intake contract (0.1.0a4, GAP-7 A1; contract only)

`accounting.posting.consequence.v1` is the account-free message producers send;
accounting alone resolves accounts, period, date and numbering from posting
rules held as `accounting.posting.*` settings. This package publishes the
contract, never the engine: `posting_contract` (typed message, canonical digest,
JSON schema, pinned `SCHEMA_DIGEST_V1`, `PostingIntake` Protocol),
`posting_catalogue` (producer role catalogues are registered data), `total_check`
(what another application's daily total may name, asked before it is booked),
`posting_settings` (declarations and fail-closed defaults; registered at
import, `rules.<owner>` and `enabled.<owner>` at composing), `posting_config` (governed
`save_posting_rules`, `schedule_output_tax_timing`, `withdraw_output_tax_timing`
and their validators), and `posting_conformance` (the kit a producer runs
against the pinned digest). `ac_0005_posting_intake` adds the append-only
`posting_intake_rows` and `posting_intake_windows` evidence tables. Neither
side imports the other: a producer pins the digest in its own repository.

The records are defined on their tables (`models`, `doctype.existing`), with
forms off: lists and record pages come from the definition, and only `service`,
`ledger` and the intake write. The statuses of months and journals are not
declared as actions yet: a declared action is then the only road that may write
the status, `audit_record.acting` opens that road only inside a money command,
and the posting intake, the month job and direct service calls are none.

`ac_0003_draft_void` adds the governed void of a never-posted DRAFT journal
(`void_draft_journal`): reason, requester, approver (the same person unless a
setting asks for another) and an approval
reference are appended as an immutable `JOURNAL_VOID` period event, and the
database refuses DRAFT -> VOID without it. A posted or reversed journal is
never voided; it is corrected only by `reverse_journal`. A void has no ledger
effect and is allowed whatever the period status, including LOCKED. Downgrade of ac_0003
refuses once a voided journal or void event exists. Creators use the kernel
`conflict_savepoint` and work inside a composed application.

Both migration directions drain parent and child writers under a transaction
local five-second lock timeout, restoring the caller's previous timeout on
success. Failure rolls back the migration and its timeout change. Downgrade is
permitted only with draft journals and no appended ledger evidence; it restores
the predecessor guard and therefore its weaker draft-era behavior. It refuses
non-draft journals (including VOID), posted ledger lines and posted dimensions.

Deterministic parent ordering avoids opposite reparent lock-order cycles within
one trigger. PostgreSQL may still abort a transaction in a child-edit versus
parent-delete or posting/FK deadlock; callers must retry the whole transaction,
never just its last statement. This is integrity-safe, not a deadlock-free API.
No release, adoption, production migration or repair of historical content is
implied by this candidate. Already altered historical source facts cannot be
reconstructed by the migration; posted ledger snapshots remain authoritative.
