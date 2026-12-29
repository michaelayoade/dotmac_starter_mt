# Changelog — dotmac-ticketing

## Seven steps take the tables that are there (unreleased, not run)

- D-2592: tk_0019 to tk_0022, tk_0024, tk_0025 and tk_0027 changed the tenants'
  tables also where an application has the platform plane alone. Corrected in
  place: never released.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of tickets failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Whose job it is, for a request to a store (unreleased, not tested)

Says which tickets are assigned to a person, so that they may ask another
application's store for them and see the requests of one's own tickets. New link: inventory (optional).

## The bin no longer asks the ticket's number (unreleased, not tested)

- `TicketHandler.number` is gone with the only road that called it; the database
  writes the number on the audit line itself.

## A category's hours are saved (unreleased, not tested)

- D-1839: saving a category with hours, and setting hours, read an id the actor
  does not have and ended in an error.

## Solvings can be listed and filed (unreleased, not tested)

- D-1849: the condition that leaves out a solving opened again too soon names its column, so the reader takes it; the report and file of `ticketing.solvings` were refused.

## A ticket with a shared file can be removed (unreleased, not tested)

- D-1896: a file the sent message also uses, or that a files hold keeps, stays
  and the ticket is removed. Before, the removal failed every time
  (`dotmac-files` `request_deletion_if_unreferenced`).

## Asked without the table (unreleased, not tested)

- `ticket_held`, `ticket_sort`, `open_counts_of`, and `AssignablePerson`, `AssignableTeam`, `bind_working_hours` are at the front door.

## Complaint classes can be made (unreleased, not tested)

- The list of complaint classes has New, Change and file import (D-1787): until
  now nobody could make one, so a ticket counting as a complaint could not be
  finished by staff. Widening: whoever holds `ticketing.administer`.

## Customers asked at its front door (unreleased, not tested)

- No behaviour change.

## The people link leaves the screens package (unreleased, not tested)

- `people_care_link` stands at the package root: loading it no longer reaches
  every screen. `RUNNING` is `lifecycle`'s. No behaviour change.

## A door for other modules that loads no messages (unreleased, not tested)

- `screens.told`: `customer_wrote`, `outage_over`, `recipient_of`. Loading it
  loads none of customers, files, records or template-studio.

## Files asked at the front door (unreleased, not tested)

- The screens take their file names from `dotmac_files`. No behaviour change.

## The portal reply is contributed (unreleased, not tested)

- `screens/portal.py` has no `install()`: loading the link is enough.

## A leaver's tickets, said by ticketing (unreleased, not tested)

- The `people_ticketing` link is ticketing's own now: same code, right and sentences. In
  "To hand over" the sort "Ticket" may stand at another place.

## Its figures say they hold no money (unreleased, not tested)

- D-1717.

## Jobs of the other application (unreleased, not tested)

- Another application may find a ticket by number or title (`ticketing.ticket.find_share`, off; D-1361).

## Unreleased

- Merging a resolved or cancelled ticket says to reopen it first, instead of
  failing (not tested).

- A ticket shows what the assignment rules chose and why (not tested).

- A late "visit sent back" leaves a ticket that was resolved or closed after the
  send-back as it is (D-816, not tested).

- A visit sent back as not good opens its ticket again and tells the handler; a
  visit done a second time is told again (D-777).

- A known outage is said in the company's own time, not world time.
- For one priority, 0 hours means no deadline and left empty means as the
  category. Hours that can't be applied wait for whoever keeps the categories (not tested).
- A category's hours can be set for one priority; they go before the category's own. (not tested)
- Ticket settings say which statuses stop the clock of a ticket with no category. (not tested)
- A category's page shows and sets its deadline hours from a day, keeps the old ones, and says which statuses stop the clock; a ticket shows "Paused since" (tk_0027). (not tested)
- Says what of a ticket may be told to an outside address: number and status.

- Comments are declared data; internal notes take `ticketing.read_internal`.

- Refusals carry a stable `refusal` code.
- Public for dependents: `FileRef`, `FileVisibility`, `COMMENT_KIND`,
  `comment_ticket_id` and `ticket_awaits_removal`.
- Kernel floor `>=0.1.0a113`: the models declare their audit columns (`dotmac_kernel.audit_columns`).
- Permanent removal from the recycle bin deletes the ticket with its comments, history, confirmations, people, links, relations and mentions (`tk_0016`; needs `record_removal.v1`). The audit line keeps only the number.
- A merge target stays in the bin while a merged ticket is not removed. An
  observer with `binned` is told of a deletion. A files port that lacks a method
  is refused by name. Platform tickets have no recycle bin, and say so.
- Tickets can be deleted, restored and removed for good (`tk_0015`,
  `dotmac_ticketing.bin`). Needs kernel a113.
- **`FilesPort` gains `remove`**: an application with its own files port must add
  it.


## 0.1.0a5 (unreleased): second shape of the draft

Not published, so reshaped in place. Compared with the first a5 draft:

- One typed `TicketActor` for every command and every line: staff, customer (or an
  e-mail-only requester), system, rule, import. Every command takes `holds`; the
  rule for each kind of actor is in `actions.py`.
- Ports take one request object per call. The guard is stated (a guard, or
  `NO_GUARD`); there is no default verdict. The timer port is removed until
  something calls it. `changed(db, scope, TicketChange)` is told in the same save
  after every real change.
- `assign` and `CreateTicket` carry a team, a person and a source (person or rule);
  the people port has a team check and team members.
- A new reason on the status a ticket is already in is saved. A command reads the
  clock once. The unguarded service writes are private.
- `tk_0002` reshaped: optional requester, opener, contact, opening-date and
  resolution fields; history lines carry the ticket version and an optional item
  kind and id, read in order by `effective_at` and then the version; the history
  is append-only by trigger as well as by grant.
- The screens are part of this package (`dotmac_ticketing.screens`, the `screens`
  extra: dotmac-ui, dotmac-files, dotmac-records). `dotmac-ticketing-screens` is gone.
  `poetry.lock` still names it and needs a relock.
- `ticket_comments.author_kind` is nullable with no default: a comment whose author
  kind nobody knows (an import) reads as unknown, never as staff. Commands always set it.

### Databases that ran the earlier drafts

A database that ran the first drafts (it holds `tk_0002` to `tk_0005` as they
were, including the kernel audit table and the outbox relay of `tk_0004` and
`tk_0005`) must not be pointed at this code. Its revision row names revisions
this lineage no longer has, and its `tk_0002` lacks the columns and the trigger
above. Its next version needs, as one deliberate operator step on a copy first:
(1) the old audit and relay tables of `tk_0004`/`tk_0005` kept or dropped on
purpose, (2) the new optional columns and the two history columns added, (3) the
history index rebuilt as `(tenant_id, ticket_id, effective_at, ticket_version)`,
(4) the append-only trigger and function installed, (5) the revision row moved to
the new head. None of that is automated, and nothing here connects to such a
database, migrates it, stamps it or restores it.

## 0.1.0a5 — unreleased

Core and screens are separate layers, and the core loads on kernel 0.1.0a107.

### Changed

- `dotmac_ticketing` (models, lifecycle, commands, reads, vocabulary, linking)
  imports no `dotmac_ui` part and no kernel part newer than a107. Lists,
  records, wording, pages, the JSON router and templates moved to
  `dotmac_ticketing.screens`, which nothing in the core imports. The full
  manifest is `dotmac_ticketing.screens.manifest.module`; `dotmac_ticketing.module`
  is the core manifest.
- The application supplies people (and teams), the recorder (audit and event),
  a guard ("may this move happen now?") and timers (declared only) through typed
  ports in `dotmac_ticketing.ports`. The core reads no `Party`, `PartyRoleGrant`
  or `Role`. The package ships no default ports.
- Commands never commit, roll back or open a savepoint of their own: the caller's
  save is the only one. `open_ticket` no longer takes `subject_id`; it takes an
  `on_created` hook that runs in the same save.
- Kernel floor corrected to `0.1.0a107` for the core. The screens are the
  `screens` extra, which carries its own floors (kernel a113, dotmac-ui a10, the
  first releases that can contain the parts they need).

### Removed (unpublished)

- `tk_0004_tenant_audit` and `tk_0005_outbox_relay`. The core no longer needs
  the kernel's audit table or outbox: the recorder port writes both. The numbers
  are retired. `tk_0001` and every released column are unchanged.

### Added earlier in this release

Staff ticket screens and the field API, now in `dotmac_ticketing.screens`. One
verify-only revision, `tk_0003_idempotency_ledger`, makes an install prove the
at-most-once ledger before the first ticket save. An assembly on a4 must bind
`idempotency_ledger.v1` before it takes this version.

## 0.1.0a4 — 2026-08-14

Moves this module off a3's implicit plane selector onto ADR-0028's explicit
assembly selection. **a3 was published**, so an assembly already on it must add a
`ModulePlaneSelection` for `ticketing`; a missing one is a hard error rather than
a default, because silence is exactly what a3 mistook for intent.

a3 read "is a tenant catalogue bound?" as "does this product want tenant
tickets?". Vendor CP separates those: it composes kernel 0001, so the catalogue
is genuinely there, while only platform tickets are wanted. Nothing is missing,
so nothing could be inferred.

### Changed

- The manifest declares `supported_plane_sets` — tenant-only, platform-only, and
  both — and `tk_0001` builds exactly the planes `selected_module_planes` names.
- The platform plane is no longer built unconditionally; `platform_api` gets
  schema USAGE only when that plane is selected, matching the tenant side.
- Kernel floor is `>=0.1.0a61`.
- Fixes `__version__`, which had been stale at `0.1.0a1` since the module's
  first release while `pyproject` and the manifest moved on — the drift class
  `dotmac-files` was caught by, now guarded here too.

## 0.1.0a3 — 2026-08-14

Makes the module installable in a platform-only assembly (ADR-0027).
**Published, then superseded by a4.**

`0.1.0a2` declared what the lineage needs instead of naming a foreign revision,
which unblocked ERP. It did not help the vendor control plane: one flat
`requires` list containing `tenant_scope_catalog.v1` meant `upgrade()` demanded a
tenant catalogue before creating ANY table — and a control plane has none,
permanently and by design. So the module that ADR-0023 made dual-plane could not
be installed by the control plane it was dual FOR.

### Changed

- The manifest declares `module_database_roles.v1` as `requires` and
  `tenant_scope_catalog.v1` as `tenant_requires`.
- `tk_0001_tickets` builds the platform plane unconditionally and the tenant
  plane only where the assembly bound a tenant catalogue, and grants schema
  USAGE to `app_user` only where there is something there for it to reach.
- Kernel floor is `>=0.1.0a60`, the release that added per-plane prerequisites.

No behaviour changes, and nothing about a built plane changes: a tenant table
still carries `tenant_id NOT NULL`, composite identity and FORCEd RLS; a
platform table is still REVOKEd from `app_user`.

## 0.1.0a2 — 2026-08-13

Declares the database EFFECTS this lineage needs instead of naming a foreign
revision (ADR-0006 D1 amendment).

### Changed

- `tk_0001_tickets` previously read
  `depends_on = ("0001_initial_tenant_schema",)`. That edge is true only in an
  assembly that runs the kernel lineage: ERP hosts `public.tenants` in its own
  lineage and can never run kernel `0001`, so the module was un-installable
  there for want of a foreign-key target. The manifest now declares
  `requires=("tenant_scope_catalog.v1", "module_database_roles.v1")`, the root
  resolves its `depends_on` from the assembly's bindings, and `upgrade()` proves
  both effects against the live catalog before any DDL.
- Kernel floor raised to `>=0.1.0a56`, the release that added the prerequisite
  contract. A kernel below it cannot import this manifest.


## 0.1.0a1 — amended 2026-08-13, before release

Split into two persistence planes (ADR-0023). Amended IN PLACE rather than
released and superseded: `0.1.0a1` was never published, has no consumers, and
`contract_consumers` is empty — so this costs nothing now and would have been a
breaking change for two products in a month.

### Why

The named cutover-2 adopter, the vendor control plane, is platform-only
(`get_platform_db` at 15 sites, zero `require_tenant`). It cannot operate
tenant-scoped tables: the RLS predicate tests a tenant GUC it never sets. That
was a current adoption blocker, not future-proofing.

### Changed — BREAKING relative to the unreleased 0.1.0a1

- `Ticket` → `TenantTicket`; `TicketComment` → `TenantTicketComment`. Both names
  are now explicit; a bare `Ticket` in a product's imports is the ambiguity the
  split exists to remove.
- `link_subject()` → `link_tenant_subject()`, joined by
  `link_platform_subject()`. Two functions rather than one with a `platform=`
  flag: a flag has a default, and whichever value it takes is the plane a caller
  gets by forgetting to think.
- Kernel floor `>=0.1.0a39` → `>=0.1.0a53`, which adds
  `ModuleManifest.platform_tables` and the platform half of the live-catalog
  contract. This is the one module whose floor is set by a kernel capability
  rather than by its own namespace allocation.

### Added

- `PlatformTicket` / `PlatformTicketComment` in `mod_tkt`: no `tenant_id`, no
  RLS, numbers unique control-plane-wide, GRANTed to `platform_api`/`app_admin`
  and **REVOKEd from `app_user`**. On that plane the revoke is the isolation.
- `TENANT_TABLES` / `PLATFORM_TABLES`, and the manifest's `platform_tables`
  declaration the kernel gate reads.
- `tk_0001_tickets` now creates four tables. No foreign key crosses the planes,
  and the kernel gate refuses one that does.

### Unchanged

The lifecycle, status vocabulary, transition guards and reason registry are
shared by both planes and import no persistence — there is a test pinning that.
One behaviour, two planes.

## 0.1.0a1 — 2026-08-11

The first release: the lifecycle, the vocabulary registry, the tables, and the
subject-linking helper. No routers yet — those land with the first adopter's
surface, so the FastAPI dependency arrives with the code that needs it.

### Added
- `lifecycle` — `LifecycleClass` (5, fixed), `Status` (9 standard helpdesk
  terms, closed), `Priority`, `Channel`, a transition table, and the
  `is_open` / `sla_clock_runs` predicates every product currently hand-writes
  as a set literal.
- `vocabulary` — the product-declared status-reason registry (ADR-0008 applied
  to a lifecycle), scoped per status, with four core reasons the module owns.
- `models` — `Ticket` and `TicketComment` in `mod_tkt`, tenant-scoped with
  composite `(tenant_id, id)` references throughout.
- `linking.link_subject` — generates a product-owned link table with real
  foreign keys, indexes, FORCEd RLS, the isolation policy and grants, into the
  **product's** lineage.
- Migration `tk_0001_tickets`, the lineage root.
- Ledger allocation `mod_tkt` / prefix `tk` / branch `ticketing` in the kernel.

### Notes
- `sla_clock_runs` counts only class `OPEN`. This deliberately diverges from
  `dotmac_sub`, whose `SLA_APPLICABLE_STATUSES` includes `waiting_on_customer`
  and `on_hold` and whose transition handler treats membership as *resume* — so
  a Sub ticket blocked on a customer burns SLA its operator could not prevent.
