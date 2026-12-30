# Changelog — dotmac-qualification

## What makes these records (unreleased, not tested)

- The records nothing names a maker of say in words what makes them
  (`made_note=`); none of them claims one the register could not check.
  Declarations only: no right, road or write changes.

## 0.1.0a2 — unreleased

- Also answers sales for a point (not tested).

- Without a point, a distance limit answers "check"; with no area in use there is no opinion (not tested).

- Answers `sales.coverage` and `customers.coverage`; an area may be a place; without data the answer is check, never no; an optional distance to a mast or access point (qu_0003, not tested).
- A coverage check can be asked to be built from its page; the application may lock a check and still never change it (qu_0004, not tested).

- Add a decision read for warrant verification: `read_decision` returns a
  `DecisionRead` (decision and case ids, subject and specification references,
  outcome, decided and expiry instants) and `verify_warrant` returns it only
  when the decision exists in the tenant, is `ELIGIBLE`, is in force at the
  verifier's explicit timezone-aware instant (`decided_at <= at < expires_at`)
  and names exactly the supplied subject reference. Any other state raises
  `WarrantRefused` carrying a closed, data-free `WarrantRefusal` reason.
- The read is read-only, takes no clock, and omits the rationale and every
  evidence fact, so a verification can never carry location, address or network
  data to its caller. A decision is the only promotion warrant; evidence stays
  observation.
- No migration, no schema change and no change to existing signatures.

## 0.1.0a1 — 2026-08-20

- Extracts Sub's qualification case/evidence/decision boundary.
- Refuses decisions without evidence valid at decision time.
- Creates three directly tenant-scoped, forced-RLS tables.
