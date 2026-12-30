# ADR-0058: ISP essential domains have ten independent owners

> **Renumbered 2026-08-23.** This record was accepted as ADR-0055 on
> 2026-08-20 and collided with ADR-0055 *Web analytics owns first-party
> observations*, accepted 2026-08-18. Resolved chronologically — the rule
> applied to ADR-0010/0011 on 2026-08-15 — so the earlier record keeps the
> number. This completes the three duplicate ADR numbers found on
> 2026-08-23; the others became ADR-0056 (Campaigns) and ADR-0057 (the
> vendor control plane).

- Status: accepted
- Date: 2026-08-20
- Decision owners: Dotmac architecture / product ownership

## Context

The thin ISP replacement needs ten capabilities that are not supplied by a
released Starter domain owner. Sub, CRM and ERP currently mix these decisions
inside product services and shared tables. Copying those tables into one generic
ISP package would preserve the monolith boundary and create parallel writers.

The exact current-source audit is
[`isp-essential-domain-sources.md`](../inventories/isp-essential-domain-sources.md).
It pins Starter `828bc0968bb68bd8401c7227ae1334366cdc4b41`, Sub
`552d0fdfce7ede36d430fe52ac1eaa4f06ee10d1`, CRM
`60daaa2dd305696636632f48505ab784110a55d2`, and ERP
`4aab56812d6fb243c814ada15c13fabea6234da8`.

## Decision

Starter supplies ten independent, tenant-plane packages:

1. `dotmac-customers` owns customer accounts, account profiles and explicit
   payer/service/contact Party references. Kernel Party owns identity;
   `dotmac-party` owns reachability, roles and Party relationships.
2. `dotmac-service-catalog` owns technical service specifications, plan
   families, characteristic definitions and eligibility-input definitions.
   Subscriptions owns commercial offers, prices, contracts, cadence and fixed
   recurring rating. *(Amended 2026-12-27, below: retired from composition.)*
3. `dotmac-qualification` owns time-bounded serviceability evidence and the
   qualification decision. Positioning and network owners publish observations.
4. `dotmac-services` owns a customer's service instance and its activation,
   suspension, restoration and termination lifecycle. Subscriptions,
   Fulfillment, Network Access and Service Access Policy remain separate owners.
5. `dotmac-usage` owns normalized immutable metering observations, append-only
   corrections and rebuildable aggregates. Network Access retains raw AAA,
   accounting and session evidence.
6. `dotmac-usage-rating` owns metered/event rating and emits immutable typed
   pre-tax obligations. It owns no fixed recurrence, invoice, tax, FX or
   receivable state.
7. `dotmac-service-access-policy` combines typed FUP, prepaid-coverage,
   collections and administrative inputs into one desired per-service access
   decision. Network Access alone projects and enforces that decision.
8. `dotmac-inbox-operations` owns queues, routing, channel-agent presence,
   assignment and operator workflow around an opaque conversation reference.
   Core Inbox owns the conversation, message, lifecycle and read cursor.
9. `dotmac-workforce` owns field/service teams, skills, shifts, availability,
   capacity, scheduling and dispatch policy around opaque work references. It
   owns neither Inbox presence nor Work Order lifecycle.
10. `dotmac-fx-policy` owns effective-dated rate observations, source
    provenance, source-selection policy and determination evidence. Kernel owns
    immutable Money/ExchangeRate values; Billing stores applied snapshots;
    Accounting owns GL consequences.

Every package has one `mod_*` schema, one independent lineage, direct
`tenant_id UUID NOT NULL` on every table, tenant-composite identities and
internal foreign keys, same-migration ENABLE+FORCE RLS and grants, a flush-only
service, typed public contracts, and no imports from a sibling module or
product assembly. Assemblies translate immutable contracts between owners.

## Cohort allocation exception

Kernel `0.1.0a85` allocates all ten namespace identities before the ten focused
package commits. This ordering is explicitly required for this programme so
concurrent work cannot choose colliding prefixes while the packages are built.
The original isolated branch proposed Services prefix `sv`; current main had
already allocated it permanently to Surveys, so integration resolved Services
to the unused `se` prefix before publication or composition.
The allocation is not a facility, release, composition, adoption or authority
cutover. Each following package commit must declare the exact allocated identity
and provide its own migration, canaries and dossier; an unused allocation may
never be repointed or reused.

## Consequences and cutover

Package existence is supply evidence only. No package enters the reference
assembly or release allowlist in this programme. A source product adopts a
package only through an exact released pin, adjudicated backfill/quarantine,
complete shadow fingerprints, a sealed one-writer switch, rollback evidence and
retirement of every displaced local writer. Cross-application synchronization
uses versioned APIs/webhooks and durable outbox delivery; no application reads
another application's database.

## Amendment — 2026-08-22: Inbox Operations executes the decision

Inbox Operations owns a routing rule only if it can execute that rule and
retain the selected rule/queue evidence. A caller may supply provider-neutral
work attributes and a Workforce/product-derived set of opaque eligible agent
references, but it may not select the queue-promotion winner. The module
combines that eligibility with fresh Inbox presence, current assignment
capacity and its durable round-robin cursor in one locked promotion path.

Queue admission serializes position allocation on the queue row. Promotion
locks the queue/front entry and eligible presence rows before it creates the
assignment and advances the cursor. A multi-queue sweep attempts one item from
every declared queue cohort; it must not take a global oldest window in which a
saturated queue can hide another queue with capacity.

Assignments and queue entries are lifecycle evidence, not one-row-per-thread
entities. Only `ASSIGNED` assignments and `QUEUED` entries are unique by
conversation. Release, promotion and cancellation settle the active row, and
a later assignment or admission creates a new history row. Migration
`io_0003_operational_safety` and package `0.1.0a3` implement this amendment.
Workforce continues to own teams, skills, shifts and field availability; this
module stores none of them.

## Amendment — 2026-08-23: technical variants require versioned values

The pre-release `dotmac-service-catalog` draft proved schema isolation and kept
commercial fields out, but its initial four-table shape stored only current
names and characteristic definitions. It could describe that download speed
was an integer without recording that a concrete technical shape was 25 Mbps.
Its `PlanFamily` also pointed to one specification, which could not group many
speed/access shapes under one stable family. That shape could not accept Sub's
technical-offer backfill and therefore was not release-ready.

Before the first release, the `sc_0001_technical_catalog` root is corrected to
make `PlanFamily` the stable grouping identity and allow many stable
`ServiceSpecification` identities beneath it. Effective-dated, evidenced
`PlanFamilyVersion` and `ServiceSpecificationVersion` rows own published
technical state. Typed characteristic values belong to a specification version;
definitions still declare their primitive type, requiredness and unit.
Consequently speed, access type, aggregation and similar technical properties
can vary without duplicating a commercial offer, while offers, prices,
contracts, subscriptions, tax and billing cadence remain outside this module.

This amendment changes no released migration bytes. As of the 2026-08-23 audit,
the repository's declared-publication oracle recorded no package tag and the
extraction dossier recorded no contract consumer; the D2 release owner must
refresh both facts before publication. Sub adoption still requires an exact
released pin, stable-id backfill, complete shadow comparison and retirement of
the offer-owned technical writers.

## Amendment — 2026-12-27: the technical service catalogue is retired

Product owner's decision. Point 2 above no longer holds.

- Plan families, plans and offers, pricing and effective dates belong to
  `dotmac-subscriptions`. Recurring billing belongs to Subscriptions and Money
  Flows. Network provisioning belongs to Network Control.
- Technical service specifications are **deferred**. No module owns them now.
  They are reconsidered when a real consumer needs technical specifications with
  versions of their own, and `dotmac-service-catalog` is not rebuilt by itself.
- `dotmac-service-catalog` leaves the active composition, the dependencies and
  the release list. Its published `0.1.0a1`, its `sc_0001` step and its schema,
  revision prefix, branch and module code stay reserved. No table is dropped
  until the data is shown absent or safely preserved and the owner decides
  (`packages/dotmac-service-catalog/README.md`).
- Subscriptions' plan families are unchanged.
- The sections above that describe the catalogue are the record of 2026.
