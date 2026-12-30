# Changelog — dotmac-customers

## The step waits for its last need alone (unreleased, not run)

- D-2606: cu_0005 named needs that another of its needs already implies, and an
  upgrade could break off on it. It still asks the database for all of them, and
  the same steps come before it. Corrected in place: never released.

## The promise of the customers holds their addresses (unreleased, not run)

- D-2576: `customer_catalog.v1` also promises `customer_addresses` with its unique
  `(tenant_id, id)`, and its check asks for it. Bind it to
  `cu_0005_party_contacts_addresses`, as `prerequisites.py` already said.

## The deletion request's note says who reads it (unreleased, not tested)

- One help sentence; nothing else changes.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The open days are the company's (unreleased, not tested)

- D-1874: why a customer left is dated at the company's midnight.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _tell_others, ask. In a
  company ahead of world time, between midnight and one o'clock: a date of
  today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## Actions that always ended in an error (unreleased, not tested)

- D-1817: a deletion or name-change request tells the staff by their id.

## Names at the front door (unreleased, not tested)

- `AddressUse`, `AddressValues`, `add_address`, `customer_for_party`, `keep_came_by` are given by `dotmac_customers` itself.

## Legal pages can be read and published (unreleased, not tested)

- D-1802: the version in force and publishing ended in an error; both now ask
  for today in the company's zone.

## Four names at the front door (unreleased, not tested)

- `find_customers`, `account_contacts`, `someone_signs_in`, `money_parties`.

## `CustomerAccount` leaves the front door (unreleased, not tested)

- A table is no other module's to read; ask by the queries at the front door.

## Adding a contact asks party for their ways (unreleased, not tested)

- Same answer as before; no table of party is read there any more.

## `people_reached` at the front door (unreleased, not tested)

- Who belongs to an account; the sign-in questions ask it too.

## `accounts_seen` at the front door (unreleased, not tested)

- All accounts of one company, closed ones too, as named columns.

## `addresses_seen` at the front door (unreleased, not tested)

## A loaded customer is closed with the person's reason (unreleased, not tested)

- Taking back a load closes with the reason typed, not a fixed text.

## A shut portal is said before anybody is invited (unreleased, not tested)
## A visit asks for its place change; customers writes it (unreleased, not tested)

- The `customers_visit_places` link is in dotmac-work-orders now. Customers stays
  the only writer: `open_place_request` (asks the visit's gate first) and
  `close_place_requests`. This module no longer needs dotmac-work-orders.

## Statuses written by their declared step (unreleased, not tested)

Account deletion requests and legal pages and acceptances name their step where
the status is written; the legal form cannot write a status. Nothing else changes.

## Openers say they are customers (unreleased, not tested)

- The customer and contact openers are marked `customer` (D-1796).

## Campaigns through a point (unreleased, not tested)

- "Message" and the customer's "Campaigns" section are in the ordinary module,
  shown only where campaigns is composed. `module_with_campaigns` and
  `campaign_audience` are gone; compose `module`. The extra `campaigns` is gone.

## Inviting a new customer (unreleased, not tested)

"New customer" has a tick "Invite to the portal", off: the same save keeps the
address and asks its owner; a sign-in is made only at their yes. New right
`customers.account.invite` (instead of `customers.account.signin` and
`access_admin.users.manage` for the customer's own person); a withdrawn sign-in
is opened again only with both. Every other phone and e-mail held for them is
told. Not tested.

## Unreleased (not tested)

- A customer asks for their account to be deleted, or withdraws it (J8; step
  cu_0022; switch off). Nothing is erased and nothing closed by the request.
## Party is used by its front door (unreleased, not tested)

- What this module takes from Party (the openers' rights) comes from `dotmac_party` itself.

## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).
- D-1456: the pages that look for doubles or change a party look up the party's opening rights.

## Status writes by declared steps (unreleased, not tested)

Paying for others, portal roles and changes of place move only inside their declared steps, also where a press or a job does it (not tested).

## 0.1.0a4 — unreleased

- A yes by e-mail does not open a sign-in withdrawn since staff pressed, unless
  they may open withdrawn sign-ins.

- `account_id_by_number` at the front door (not tested).

- The customer's timeline says who sees what stands on it: each line by that record's own right (D-1358).
- Publishes what a module says on the customer's timeline (`Source`, `Moment`, `Account`, `money`, `TIMELINE_POINT`) at its front door (not tested).
- Ending somebody's portal access works again, by its button and when their
  contact ends, two persons are merged, the customer is closed or their sign-ins
  are withdrawn: each goes by the step "End" (D-1289; all were refused; not tested).
- A customer who didn't say yes to a payer is not asked again for the days set
  (D-1286, not tested).
- A payer asks, from the portal, to pay for another customer's number and stops
  again; closing ends it (`cu_0021`, both portal switches off, not tested).
- Inviting somebody whose address is not confirmed works again: it ended in an error (D-1208, not tested).
- The at-risk list and the retention case page ask the rights of the facts; without that those rows were hidden from everyone (D-948, the same fault; not tested).
- A change of place moves by its declared steps on every road: noted by staff,
  asked and said on a visit, closed after it, answered by the map supplier
  (D-1061; it was refused there; not tested).
- Every step of such an agreement works: New, Agree, Stop, End and closing the
  customer; the payer's list follows by its own steps (D-1288; not tested).
- An agreement that one customer pays for another, off until the company switches it on: asked, agreed by the customer (in the portal, or staff saying how), ended by either side. No money moves by it yet.
- Says what of a customer may be told to an outside address: number and status; name, address (town and state), phone and mail only where ticked.

- List actions name their kind (close = hard: reason and count) and refuse with
  declared words.
Three verify-only revisions, `cu_0002_tenant_audit`, `cu_0003_identity_admin`
and `cu_0004_tenant_settings`: an install proves the tenant audit trail and the
identity administration the commands call, and the settings the screens read.
Bind `tenant_audit_log.v1`, `identity_admin.v1` and `tenant_settings.v1` before
taking this version. The kernel floor rises to a113.

### Added

- Staff screens on the `staff` surface (`staff_admin` facet): customer list
  (filter by status and segment, search, sort, page), customer page, and the
  open, edit and status forms. Permissions `customers.read` and
  `customers.manage`; audit actions `customers.account.open`, `.rename`,
  `.status` and `.profile`. No migration.
- `list_customers`, `count_customers` (one filter, same rows), `customers_by_id`,
  `list_segments`, `open_person_account` and the audited `commands` module.
- `CustomerPorts` / `install_customer_ports`, `load_customer_preview`,
  `search_customers`, `preview_loader` and `search_function` for Quick View and
  the workspace search. A value that cannot be said is a `StateValue`.
- The dossier no longer mentions a shadow run; reconciliation is against the
  migrated records.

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

## 0.1.0a5 (unreleased, not tested)

- A customer is a person or a company, made by Party's one road; doubles shown first.
- Status changes by named steps, with Blocked and Disabled; reason where the step asks one.
- Contacts with a mark per kind of message (`marked`), addresses picked from Place.
- Right `customers.identity`. Depends on `dotmac-party`. Lineage step `cu_0005`.
