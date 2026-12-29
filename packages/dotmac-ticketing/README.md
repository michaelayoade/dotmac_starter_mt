# dotmac-ticketing

A product-neutral ticket lifecycle. ERP, Sub, the vendor control plane and
future products consume one module and declare their own variants on top.

They consume independent installations. Each application pins the package,
runs the lineage in its own database and owns its own rows; no application
queries another adopter's `mod_tkt` schema. Cross-application ticket data moves
through Integrator capabilities and versioned product ports. A product keeps a
typed observation or rebuildable projection only for a named local reader
(ADR-0024); correlation alone stays an opaque Integrator reference. A remote
status never writes a local ticket lifecycle directly, and provider-specific
mapping never enters a product or this package.

## The layering

| layer | owner | extensible | decides |
|---|---|---|---|
| **lifecycle class** — `open`/`waiting`/`resolved`/`closed`/`cancelled` | module | **no**, fixed at 5 | does the SLA clock run, does it count as open |
| **status** — 9 standard helpdesk terms | module | **no** | what a UI calls it; which transitions are legal |
| **status reason** | **product declares** | yes | *why* it is in that status; filterable, drives routing |
| **tag** | operator | yes | searchable only, no behaviour |
| **comment** | anyone | — | narrative, never queried for behaviour |

A product extends the **reason** layer and never the status layer. That is what
keeps `lastmile_rerun` — a fiber last-mile field operation — from becoming a
ticket state every other product carries.

The evidence for the split is in the starter's
`docs/inventories/ticket-sources.md`: all sixteen references to Sub's two ISP
statuses put them in a set alongside the standard ones, and not one branches on
them individually. They were never behaving like statuses.

## Two planes, one lifecycle (ADR-0023)

The same capability runs in two security contexts, so the **storage** is split
and nothing else is. The table above — classes, statuses, reasons, tags — is
shared, and the lifecycle engine imports no persistence at all.

| | tenant plane | platform plane |
|---|---|---|
| classes | `TenantTicket`, `TenantTicketComment` | `PlatformTicket`, `PlatformTicketComment` |
| tables | `tickets`, `ticket_comments` | `platform_tickets`, `platform_ticket_comments` |
| `tenant_id` | `NOT NULL` | absent |
| isolation | FORCEd RLS + tenant policy | GRANT platform roles, **REVOKE `app_user`** |
| number unique | per tenant | control-plane-wide |
| link helper | `link_tenant_subject()` | `link_platform_subject()` |

A product data plane (ERP, Sub) uses the tenant plane; a control plane (the
vendor CP) uses the platform plane. **No foreign key crosses them** — they share
a lifecycle, never a row — and the kernel's live-catalog gate refuses one that
does.

The bare table name is the tenant plane, because multi-tenancy is the fleet's
default. The Python classes are explicit on both sides, because a bare `Ticket`
in a product's imports is exactly the ambiguity this removes.

## Subjects

There are no `subscriber_id` / `project_id` columns. A ticket has many subjects
(Sub's has six, ERP's five), so they live in **product-owned link tables** with
real foreign keys, generated into the product's own migration:

```python
from dotmac_ticketing import link_tenant_subject


def upgrade() -> None:
    link_tenant_subject(
        table_name="sub_ticket_subscriber",
        subject_table="subscribers",
        subject_column="subscriber_id",
        on_delete_subject="RESTRICT",  # required — no safe default
    )
```

The tenant helper emits the table, both foreign keys (the ticket side composite
on `(tenant_id, ticket_id)`), the indexes, `ENABLE`+`FORCE` row-level security,
the isolation policy and the grants. Hand-writing that is where the RLS policy
goes missing.

On the control plane, `link_platform_subject()` is the counterpart — a vendor CP
links a ticket to a `vendor_accounts`, `deployments` or licence-delivery row the
same way:

```python
from dotmac_ticketing import link_platform_subject


def upgrade() -> None:
    link_platform_subject(
        table_name="vcp_ticket_vendor_account",
        subject_table="vendor_accounts",
        subject_column="vendor_account_id",
        on_delete_subject="RESTRICT",
    )
```

It emits no tenant column and no RLS — there is no tenant context to populate or
test — and instead GRANTs to the platform roles and `REVOKE`s from `app_user`,
which is what isolates that plane.

**Ordering:** the generated FK targets `mod_tkt.tickets` or
`mod_tkt.platform_tickets`, so this module's lineage must run before any product
migration that calls either helper.

## Categories, reasons and settings

One category list, up to two levels, as tenant data (`categories.py`). A
category can name the links a ticket of it needs, as **groups**: kinds in the
same group are alternatives (one is enough), a kind alone in its group is
required. Until groups are set, any one needed kind is enough (the `any_of`
column defaults to 1, so all kinds of a category start in one group). Hours are
not stored here: saving a category tells the `categories` port with the
category's id and its hours, and the wiring writes them to the clock module.
Reasons are tenant rows over the code-declared ones; settings are one typed row
per tenant, read through `settings.read_settings` (the defaults when there is
no row).

## What the application must do

- **Reads check no rights.** `comments_for`, `comment_history` and
  `list_ticket_changes` return what the caller asks for: the application decides
  who may ask (staff for notes and history, a requester only for public comments
  through `customer.py`).
- **A hook failure is not to be swallowed.** The observers, the recorder and the
  guard run inside the caller's save. If one raises, the caller must roll back;
  catching the error and committing would keep a change the hook never saw.
- **Imported numbers.** After an import, start the application's number port above
  the highest imported number; an imported number already in use is refused by
  name (`number_taken`).
- **The timer run** (`settle_due`) never waits for a ticket another save holds: it
  leaves it asked, counts it in `SettleRun.skipped` and the next run takes it.
  Run it again; do not treat `skipped` as a failure.
- **`withdraw_confirmation` returns `None`** when nothing is waiting (the customer
  already answered, or it was withdrawn): check for `None` before reading
  `.state`.
- **Statuses and channel in use** are tenant settings (`disabled_statuses`,
  `default_channel`; read the statuses that can be chosen with
  `settings.statuses_in_use`). A switched-off status cannot be chosen, but its
  tickets stay visible and can be moved out; `settings.REQUIRED_STATUSES` cannot be
  switched off. `reasons.reason_labels` gives a short label per reason, renamable
  per tenant with `TicketSettings.reason_labels`. `relations.same_requester` says
  whether two tickets have the same requester. A bulk status change takes one
  reason, checked per ticket (`bad_reason`).
- **Quiet tickets** stay quiet: `quiet` is stored on the ticket and carried by
  every later change and event.
- **Going down a revision** (`tk_0006` to `tk_0012`) is refused while the data it
  made exists (categories, removed comments, mentions, confirmations and so on);
  empty it on purpose first.

## Status

`0.1.0a1` ships the lifecycle, the vocabulary registry, four tables across two
planes and both linking helpers. Routers, schemas and admin screens land with
the first adopter's surface.

**First adopter: ERP** (Michael's 2026-08-13 direction; ADR-0017's ticketing
amendment). It is where the duplication actually costs something, so the
vocabulary is proven against a live support estate before anything greenfield is
built on it. Only ERP-owned internal work moves; ERPNext/CRM ticket rows are
archived and retired from ERP's operational schema. Remote work creates a
separate ERP-owned ticket only when an ERP workflow explicitly requires it.
The trade is that the programme inherits ERP's E8
Organization-to-Tenant gate as a hard prerequisite. The vendor control plane is
cutover 2 — greenfield, no rows to migrate. Plan:
`docs/superpowers/plans/2026-08-13-ticketing-erp-vendor-cp-adoption.md` in the
starter.

## People, links, relations, bulk, duplicates and automation (T2)

- `people.py`: one main assignee (the ticket's own `assigned_to_id`) and any
  number of people in the roles the application declares; undeclared roles are
  refused. `links.py`: links of the kinds the module holds; kinds the
  application holds are changed there. `relations.py`: `relate` and `unrelate`
  (related, duplicate; every removal leaves a history line) and `merge`, which
  locks both tickets in id order, moves comments, mentions, files, people and
  links keeping one of each, and marks the source merged.
- A command that changes nothing writes nothing: no version, no history line,
  no audit line, no event, no observer call.
- `priority_source` and `team_source` (`chosen`, `category`, `default`) say who
  set them. Only a priority or team nobody chose follows a change of category.
  Imports and existing rows count as chosen.
- `bulk.py`: `preview_bulk` writes nothing and returns a key; `apply_bulk`
  recomputes it and refuses if anything moved, then applies ticket by ticket
  with a result per ticket (done, or skipped with a code). The core opens no
  savepoint: pass `each` to run every ticket in the application's own unit.
- `duplicates.py`: scoring with the tenant's weights and thresholds; link kinds
  can be exclusive (a different value rules the ticket out) or need a similar
  title.
- `automation.py`: the triggers (events and their payload fields) and actions
  (commands and their typed inputs) a rule may use, and what Sub has that this
  does not.
