# Changelog — dotmac-workflow-runtime

## Unreleased (28 December 2026)

- Removed: the workflow run, checkpoint and repair record definitions and the two
  execution rights are gone (left over). The execution calls stay; the
  automations are unchanged. The table, its rows and its upgrade steps stay.

## A rule run says what makes it (unreleased, not tested)

- `workflow_runtime.automation_run` declares `made_by=`: the clock's rules and
  "try again". The run a record change notes is not named: the register reads
  no insert through `__table__`. A declaration only.

## A rule can name a record its owner may read (unreleased, not tested)

- D-1711: a rule's context asks the owner's read of each installed record kind.

## A loaded record starts no rule (unreleased, not tested)

## Who changes automations opens them (unreleased, not tested)

D-1779, widening: `workflow_runtime.automations.manage` opens `workflow_runtime.automations.read`, so whoever may make and change rules also sees the names and runs of all rules; a run's record title only with that kind's own right, as before.

## Says whether a rule is on for a kind (unreleased, not tested)

- D-1669: no run is noted for what a load from a file makes or changes, also in work it queued.

## Names the scheduled rules that are switched on (unreleased, not tested)

- Answers `automation_port.scheduled_rules`.

## 0.1.0a1 — 2026-08-22

- Other modules hear the same record events through `workflow_runtime.record_happened`.

Published, installed back from the private index, conformance-checked and
tagged from exact protected-main revision `8f52abc4` by release run `32570447051`.
The composition check registered this manifest alongside forms
against published kernel `0.1.0a88` before the tag was written. Publication
composes nothing into an assembly and adopts nothing.

- Port ERP's execution/retry evidence into a tenant-only resumable runtime.
- Add deterministic checkpoint order, expiring claims, bounded attempts and
  evidence-bound operator repair without importing a product effect handler.
