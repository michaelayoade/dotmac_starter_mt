# Changelog — dotmac-operational-escalations

## Unreleased (28 December 2026)

- Removed: the escalation participant record definition is gone (left over). The
  calls stay. The table, its rows and its upgrade steps stay.

## What makes these records (unreleased, not tested)

- The records nothing names a maker of say in words what makes them
  (`made_note=`); none of them claims one the register could not check.
  Declarations only: no right, road or write changes.

## Template Studio is used by its front door (unreleased, not tested)

- What this module takes from Template Studio comes from `dotmac_template_studio` itself.

## An alert somebody has taken ends too (unreleased, not tested)

`cancel_for_subject` ends the taken ones as well as the open ones, and keeps who
had it. Left live, a taken alert stopped every later warning of the same thing
(D-1684).

## An escalation raised by an event is offered (unreleased, not tested)

`definitions.raised_by_events`: what a module raises from an event is offered on
the Escalations page (D-1423; not tested).

## 0.1.0a2 (unreleased)

- `outbox.OutboxEvents`: the events port for an application with no bus of its own (not tested).

- Escalations of a removed record are deleted with it (`oe_0003`; needs `record_removal.v1`).
Contracts first: `EscalationEvent`, `RaiseOutcome`, the roster and room requests,
the views, the import requests and the signatures of the new commands and reads.
Migration `oe_0002`, the command and read bodies and tests are in. Review fixes: replacing an active version queues on the policy row; policies can be switched off and on; an event key counts per subject; severity words and ranks are stored settings (starting data in `STARTING_SEVERITIES`, a minimum must be one of them, an uncomparable severity has its own skip reason); cancelling for a subject takes OPEN ones only; owner and watcher changes never break a save; `due_to_send` pages by cursor over OPEN ones; settling locks and reloads; events go through `EscalationPorts`; imports refuse and name what the module does not apply. The older command names stay exported.

## 0.1.0a1 — 2026-08-22

- Extracts Sub's operational escalation boundary
  (`app/models/operational_escalation.py`).
- Replaces the source's mutable policy row with immutable policy versions:
  editing Sub's policy silently rewrote the terms every already-open escalation
  had been raised under, and nothing could read back what it said at the time.
- Enforces exactly one ACTIVE version per policy in the database, not only in
  the writer, so a concurrent activation cannot leave two.
- Leaves delivery out entirely — the source stored delivery rows beside the
  policy, which made the escalation owner the delivery owner.
- Keeps cancellation distinct from resolution: resolution says the condition
  ended, cancellation says the escalation was wrong, and collapsing the two
  loses the only signal that a policy is misconfigured.
- Creates three directly tenant-scoped, forced-RLS tables.
