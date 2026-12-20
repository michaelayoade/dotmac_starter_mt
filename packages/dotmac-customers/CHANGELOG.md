# Changelog — dotmac-customers

## 0.1.0a3 — unreleased

### Added

- `get_account_by_party_reference(db, *, scope, party_system, party_reference,
  role, required=True)`: read-only, tenant-scoped lookup of the account linked
  to an external party reference and role. Missing raises `NotFound` when
  required; more than one matching account always raises `Conflict`. It returns
  the account of any status, so callers check `account.status`. No migration.
- `ensure_party_account_holder(db, *, scope, party_system, party_reference,
  role, display_name, account_number: Callable[[], str], status=PROSPECT)`:
  returns `PartyHolder(account, created, reopened=False)` for the single holder
  of a tenant, party and role, creating the account and its party link in one
  savepoint when none exists. A transaction-scoped PostgreSQL advisory lock on
  (tenant, party, role) serialises concurrent first calls so the loser reuses
  the winner's account and never raises. `account_number` is called only on the
  create path under the lock, so reuse allocates nothing. `status` is PROSPECT
  or ACTIVE. An empty `display_name` blocks creation only, never reuse.
  SUSPENDED holders are reused as they are, never reactivated. A CLOSED holder
  is reopened to the call's `status` (PROSPECT by default, so intake never
  activates) inside the same lock and savepoint and returned with
  `created=False, reopened=True`: Michael's 2026-12-15 decision that a returning
  customer reuses the old account. If a direct `reopen_account` commits first,
  the live account is reused as it is (`reopened=False`), never refused with a
  `Conflict`. A reopen restores the old account (id,
  number, contact links, display name; Sub decides whether to rename). Old
  subscriptions and services are not resurrected and any balance stays with
  Billing. Over-width values raise `FieldTooLong`, never truncated. No
  migration; no unique index.
- `reopen_account(db, *, scope, account_id, target=PROSPECT)` returns
  `ReopenResult(account, reopened)`: CLOSED -> `target` (PROSPECT or ACTIVE,
  otherwise `ValueError`), the only path out of CLOSED (Michael, 2026-12-15).
  `transition_account` still refuses CLOSED as terminal; its allowed transitions
  are unchanged. Idempotent when the account is already at `target`
  (`reopened=False`); any other non-CLOSED account raises `Conflict`. The row is
  locked `FOR UPDATE` and refreshed, so two direct callers cannot both report a
  reopen. Tenant-scoped; id, number, links and display name never change. The
  caller records the audit event.
- `transition_account` locks the row (`FOR UPDATE`, refreshed) before checking
  the transition. Published versions read it unlocked, so a concurrent change
  could overwrite a committed CLOSED. The allowed transitions are unchanged.
- Typed refusals, all exported: `PartyHolderAmbiguous(Conflict)` (also raised by
  `get_account_by_party_reference`), `AccountNumberTaken(Conflict)` (also from
  `create_account`), `HolderIsolationRequired(CustomerError)` (not a Conflict:
  the transaction is not READ WRITE READ COMMITTED on PostgreSQL) and
  `FieldTooLong(ValueError)`. Existing `except Conflict` callers keep working.

Allocated version; not yet published. Publication is a separate
`workflow_dispatch` of `release-module.yml`, and no consumer adoption is implied.

## 0.1.0a2 — 2026-11-20

### Added

- `rename_account(db, scope, account_id, display_name)`: the single governed
  writer of `display_name` after creation. Required, at most 200 characters,
  idempotent for an unchanged name, tenant-scoped, refused (`Conflict`) on a
  CLOSED account. No migration; account id and number are never changed.

### Changed

- `create_account` and `link_party_reference` import `conflict_savepoint` from
  the engine-free `dotmac_kernel.transactions` (same function object as
  `dotmac_kernel.db`'s re-export), because a strict-bound composed runtime
  refuses `dotmac_kernel.db`. The kernel floor is raised from a91 to a98, the
  first published kernel that exports it there.

## 0.1.0a1 — 2026-08-20

### Added

- Product-first extraction of Sub's customer account/profile boundary.
- Typed, opaque Party references without duplicating Party identity or contact
  reachability.
- Three tenant-scoped tables with composite internal identity and forced RLS.
