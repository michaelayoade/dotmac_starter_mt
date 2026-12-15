# Changelog — dotmac-customers

## 0.1.0a2+dev — source preparation, unpublished

### Added

- `get_account_by_party_reference(db, *, scope, party_system, party_reference,
  role, required=True)`: read-only, tenant-scoped lookup of the account linked
  to an external party reference and role. Missing raises `NotFound` when
  required; more than one matching account always raises `Conflict`. It returns
  the account of any status, so callers check `account.status`. No migration.
- `ensure_party_account_holder(db, *, scope, party_system, party_reference,
  role, display_name, account_number, status=PROSPECT)`: returns the single
  account for a tenant, party and role, creating the account and its party link
  in one savepoint when none exists. A transaction-scoped PostgreSQL advisory
  lock on (tenant, party, role) serialises concurrent first calls so the loser
  reuses the winner's account and never raises; it requires READ COMMITTED on
  PostgreSQL. More than one existing holder raises `Conflict`. An empty
  `display_name` blocks creation only, never reuse. No migration; no unique
  index is added.

This is not a bare successor allocation, package release or consumer adoption.
Git-hosted CI remains required.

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
