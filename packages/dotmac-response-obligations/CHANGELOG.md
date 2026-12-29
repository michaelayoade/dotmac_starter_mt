# Changelog — dotmac-response-obligations

## A stored policy says whether it is active (unreleased, not tested)

- D-1838: `PolicyRef` gets `active`, which the ticket flows ask. With a clock
  policy stored, setting a ticket's due date ended in an error.

## Unreleased

- `apply_stop` takes `stops_over`. (not tested)

## 0.1.0a2 (unreleased)

- Due and warning times count an installed company calendar; times already set do not move.

One clock per subject, settings as data, five faults closed. Contracts first:
`SavePolicy`, `SetTarget` (match kind, list, reference, no target), `StartClock`
(facts, typed due time), `ClockFacts`, `Subject`, `ClockView`, `DueRun`,
`ImportClock`, the read filters, and the command and read signatures. The old
command names stay exported.

- Clocks, pauses and observations of a removed record are deleted with it (`ro_0003`; needs `record_removal.v1`).
- `ro_0002_clock_rework`: policy settings and stop codes, matched targets that
  are retired rather than edited, rounds, a copy of the promise on the clock, no
  target / no due time, `next_check_at`, `due_revision` on observations, free
  wait codes, the live rule per subject type. Downgrade works only while nothing
  of the new shape exists.
- Fixed: finishing or cancelling counts an open wait; late clocks no longer fill
  the run; the late alert is keyed on the due-time revision; changing a target no
  longer changes running clocks; a ticket and a task with one reference no longer
  clash.
- Changed: `set_target` returns the row id; `start_clock` returns a `ClockView`
  or nothing (no matching target, no clock); a policy made with
  `register_policy` promises the first response, one made with `save_policy`
  starts with it off.

Loads and runs on kernel 0.1.0a107 with nothing newer. No feature, no migration.

- `conflict_savepoint` comes from `dotmac_kernel.transactions` (the engine-free
  public surface, a98), not the eager `dotmac_kernel.db`. Floor `>=0.1.0a98`.
- The sweep's two events are written through an application port bundle
  `ObligationPorts(events=...)`, installed once like Ticketing's ports
  (`dotmac_response_obligations.ports`), in the caller's save, instead of straight
  to the kernel outbox. `dotmac_response_obligations.reference.KernelEvents` is the
  small default for the reference application.

## 0.1.0a1 — 2026-08-24 (unreleased)

- Extracts the response-time clock product-first from Sub's
  `sla_policies`/`sla_targets`/`sla_clocks`/`sla_breaches`, which already
  carried `entity_type` on both policy and clock. ERP recomputes a target at
  read time with no clock and no pause; CRM keeps a third copy.
- Adds tenancy, composite parent keys and forced RLS in revision 1 — the source
  is a single-schema application and has no tenant column at all.
- Four obligation kinds (`FIRST_RESPONSE`, `NEXT_RESPONSE`, `QUEUE_WAIT`,
  `RESOLUTION`) as separate clocks, because they start and stop at different
  moments and a desk can hit one while missing another.
- Targets resolve priority-specific first, then the `NULL`-priority default. A
  partial unique index makes "one default per policy and kind" real despite
  PostgreSQL permitting many NULLs in a `UNIQUE`.
- Itemises paused time. The source keeps only `total_paused_seconds`, so "why
  was this clock stopped for fourteen hours" has no answer;
  `sla_clock_pauses` records each interval with a required reason.
- Business hours arrive as `PauseReason.OUTSIDE_BUSINESS_HOURS` rather than a
  calendar engine, so there is one time-arithmetic implementation, not two.
- A breach is an append-only observation with NO status. The source's
  open/acknowledged/resolved is the escalation decision
  `dotmac-operational-escalations` owns; `sweep_due_clocks` returns
  `EscalationRequested` values and enqueues two declared outbox events instead.
- `due_at` is stored and moved by a resume, never derived at read time, so the
  sweep can read the front of `(tenant, status, due_at)` rather than rescanning.
- A `PAUSED` clock is excluded from the sweep: nobody owes an answer while the
  promise is stopped.
- Completing after `due_at` settles the clock as `BREACHED` with a settlement
  instant — late completion does not erase the breach.
- `start_clock` is idempotent on `dedup_key`, and a partial unique index stops a
  subject holding two live clocks of the same kind.
