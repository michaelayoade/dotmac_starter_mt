# dotmac-publishing changelog

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: _earlier. In a company
  ahead of world time, between midnight and one o'clock: a date of today is
  taken where it was refused as later than today (wider), and what ended
  yesterday counts as ended (narrower). Stored moments and days already stored
  stay as they are.

## A refusal is said, not "something failed" (unreleased, not tested)

D-1356: sentences for a person are a `Refused...`, a kernel refusal too; the
module's other bare errors are faults and start "fault: ".

## Delivery and attempt states say their record (unreleased, not tested)

The class is named where a delivery or an attempt changes state, so the status
check sees the declared mover. Nothing else changes.

## 0.1.0a1 — 2026-08-20

Published, registry-verified and tagged from exact protected-main revision
`8f99413` by release run `32348989950` in composition with media observations,
content and `dotmac-kernel 0.1.0a81`.

Initial product-first tenant publication owner extracted from Mkt scheduling,
per-target delivery and partial-success behavior.

### Added

- immutable digest-addressed publication snapshots and explicitly ordered,
  distinct opaque targets;
- retry-safe per-target attempt history with transactional outbox commands;
- deduplicated normalized delivery observations and one aggregate reconciler;
- typed timer scheduling/acceptance/cancellation seam with stale-generation
  refusal;
- independent `pb` migration lineage with four forced-RLS tenant tables; and
- source dossier, retirement ledger, lifecycle/service parity and PostgreSQL
  isolation canaries.

### Corrected from source

- explicit `partial` rather than reporting any-success as global publication;
- retained all-failed evidence rather than losing it through caller rollback;
- provider transport after commit rather than direct API calls in a transaction;
- immutable attempts/observations instead of overwriting one delivery row; and
- cancellation/evidence retention rather than hard-deleting publication facts.
