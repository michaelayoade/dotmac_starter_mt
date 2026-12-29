# Changelog

## Asking for a visit from an outage (unreleased, not tested)

- D-1972: new right `network_assurance.incident.ask_visit`: a draft visit for an
  outage, nothing more. Planning it stays with `work_orders.visit.change`. A
  role made from the standard pack before gets it when the pack is applied
  again. No upgrade step.
- D-2008: while a visit for the outage stands, and once the outage is over, a
  second ask is refused in words; after the visit ended it makes a new draft
  ("-2", "-3"). The ask is written to the outage's history.

## Ticketing is loaded without its messages (unreleased, not tested)

- Asks `dotmac_ticketing.screens.told` (and `screens.points`), not
  `screens.notices`. No behaviour change.

## Rights a page looks up (unreleased, not tested)

- D-1453: a page looks up the rights its own code and its boxes ask (the start check's findings).

## Completeness answers (unreleased, not tested)

Says of what it asks over the network's links, when and who sees what comes of it (not tested).

## 0.1.0a2 — unreleased

- A hit customer with nobody to tell says why (not tested).
- Where no customer is found behind what an outage names, the count stays empty and the page says what is unknown (na_0003; not tested).
- A customer counts as told only when a message was made (not tested).
- A customer hit while there was nobody to tell is told once there is; hit, tellable and told are kept apart. What is behind a thing is followed to the end. Tickets and visits from an outage are two links of the module, no longer a piece of the application (not tested).
- A serious alarm proposes an outage; nobody is told until a person confirms it, and a proposal whose alarm ends is dropped (not tested).

- An affected item is expanded to what hangs behind it (not tested).

- Outages and maintenance have screens drawn from their definitions, with
  declared actions: add affected, investigating, monitoring, solve, make a
  ticket or visit, cancel maintenance.
- The services an outage touches are no longer kept here (`na_0002` removed,
  never released): whoever keeps services answers at
  `network_assurance.who_is_hit`.
- Each affected customer is told once when an outage starts and when it is
  solved, through notices. Depends on template studio.
- New point `network_assurance.follow_up` for who makes the ticket or visit.

## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32482118816`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_netassure` lineage (`na` revision prefix).
- Owns network incident/outage, maintenance, impact classification,
  notification evidence, SLA evidence and escalation recommendation lifecycle.
- Exposes `versions_dir()` as the public installed-lineage locator.
