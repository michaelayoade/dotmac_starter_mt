# Changelog — dotmac-usage

## Steps say `public` (unreleased, not tested)

- D-2444: us_0004 named `tenants` or `parties` without a schema, which
  holds only while `public` comes first. Corrected in place: never released.

## Only what is certain (unreleased, not tested)

- A report kept late is not passed by the reading place; one whose login was made
  afterwards is read again; a new report reads only the one before it and those
  after it.
- No part of a counter rise across a month's end or a change of holder is counted; it
  is kept with its reason and size. The setting "Use across a change of holder" is gone.
- Of two reports of one moment the higher counts. Kept reports are read in groups,
  the place saved with each. Days not read hold up nothing; accepting a month is gone.
- Step us_0006, which only adds.

## Only above the highest counter (unreleased, not tested)

- A counter that went back counts nothing until it passes the highest so far; it
  was taken as restarted and counted whole.

## The list opens once a record exists (unreleased, not tested)

- D-1954: the list, page and buttons of counted days of use failed as soon as one record
  was there: a button's opening left questions out. No check, right or amount
  changes.

## Customers is used by its front door (unreleased, not tested)

- What this module takes from Customers comes from `dotmac_customers` itself.

## Data that holds no money says so (unreleased, not tested)

- D-1717.

## 0.1.0a3 — unreleased

- `first_read`: the day of the first reading held of a service (D-1300; not
  tested).
- The settings have a page (not tested).
- A report page, use per day, added up by day.
- A session first seen long after it started (or before its server was ever
  seen) counts only what grows from then; those days are unread (us_0005,
  not tested).

## 0.1.0a1 — 2026-08-20

- Extracts Sub's normalized usage fact boundary.
- Separates immutable observations, corrections, and rebuildable projections.
- Creates three directly tenant-scoped, forced-RLS tables.
