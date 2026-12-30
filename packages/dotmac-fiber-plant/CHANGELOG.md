# Changelog

## A key is made once (unreleased, not run)

- D-2577: fp_0009 no longer makes the key fp_0008 already made with its column.
  Corrected in place: never released.

## What makes these records (unreleased, not tested)

- The records nothing names a maker of say in words what makes them
  (`made_note=`); none of them claims one the register could not check.
  Declarations only: no right, road or write changes.

## A printed day is the company's (unreleased, not tested)

- D-1880, D-1881: a day printed or taken from a stored moment is the company's
  (was world time). Ahead of world time, from 23:00 to 00:00 world time, it now
  says the next day. Files and records already made stay as they are.

## The day and the kobo are the company's (unreleased, not tested)

- D-1874: a day is the company's, not the world's, in: apply_change, retire.
  In a company ahead of world time, between midnight and one o'clock: a date
  of today is taken where it was refused as later than today (wider), and what
  ended yesterday counts as ended (narrower). Stored moments and days already
  stored stay as they are.

## Unreleased (not tested)

- D-1331: answers PON access whether a cable end of a given name stands (`named`; not tested).
- Needs kernel 0.1.0a115: its definitions and pages use parts first in that kernel; `conflict_savepoint` comes from `dotmac_kernel.transactions` (not tested).
- Design versions with review and issue, a plant change names the issued design it was built to, and fibre tests at installation that pass or fail by a setting.
- A splitter port is free, reserved or used; it is reserved and released by action, and a reserved one takes no cable end.
- A fibre point can say how many cable ends it takes; a splitter's cable end names a free port of it (fp_0006; not tested).
- The coverage answer to sales has the shape sales asks (D-419; not tested).

- A strand can be traced from one end to the other. Plant changes are asked and recorded; approval through the approvals module is a setting that starts off (fp_0005).
- Strands, splices and strand ends have lists and forms; a cable's missing strands are added in one action, coloured in the order the company sets (fp_0004).

- Fibre points, cables and splitter ports can be retired with a day (fp_0003). Retired ones are not offered for coverage.

- Answers a reseller whether a point can be served: yes, no or unknown, nothing more.

- Answers ``sales.coverage``; it measures distances itself (setting ``cabinet_reach_m``) unless another module contributes to ``fiber_plant.reach``.
- `reach.serving_points`: the cabinets and splitters on the map and which have room, for coverage answers (not tested).
- Splitters and their ports; forms through the module's commands; map points and lines (not tested).
- List and record pages from definitions of its tables; read and change rights.

## 0.2.0a1 — unreleased

- Replace domain computation with a private batched Rust extension behind the existing Python API.
- Ship a platform-specific CPython wheel and a complete locked native source archive.
- Keep authorization, persistence, transactions and audit with their existing Python owners.


## 0.1.0a1 — 2026-08-21

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `bfc112fc` by release run
`32482437611`. Publication is supply-chain evidence only; it composes no product
and moves no authority.

- Adds the tenant-only `mod_fiber` lineage (`fp` revision prefix).
- Owns outside-plant structures, cables, strands, splices, terminations,
  continuity, field evidence and controlled as-built changes.
- Exposes `versions_dir()` as the public installed-lineage locator.
