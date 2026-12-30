# Support flows source inventory

What `dotmac-support-flows` composes, and where the two products wire the same
steps today. Read on 22 December 2026 from the working trees at
`dotmac_sub` c7707880232c9298ef89c24a1aea66d35bd3a1e6 and `dotmac_erp`
74fa788ae562905e4c8a1fcd46616585e4bf7694. The Sub tree had uncommitted
changes, none under `app/`. Nothing was run in either tree.

## Sub: the steps are wired inside the ticket service

All in `app/services/support.py`.

| Step | Where |
|---|---|
| create: auto assignment | line 2670 (`_apply_auto_assignment`, defined 1815; rules 1776, region fallback 1697) |
| create: time targets and clock | lines 2674 (`_apply_sla_policy`) and 2679 (`create_sla_clock_for_ticket`) |
| create: automation rules | line 2684 |
| update: auto assignment, then targets | lines 3952 and 3954 |
| update: automation rules | lines 4022 and 4056 |
| "auto assign" asked by a person | line 4174 |
| breach and escalation planning | line 3555 (`consume_sla_breach_due`) |
| rating request | lines 3045-3055 and 3088 |

## ERP

`app/services/support/ticket.py` has `create_ticket` (line 243), `update_ticket`
(309), `update_status` (462) and `assign_ticket` (568). A text search of it and
of `comment.py` found no clock, escalation or rating call. `sla.py` calculates
and reports. Whether another ERP path wires these steps: **not established**.

## What the package does (read from its code)

| Step | Where in `src/dotmac_support_flows` |
|---|---|
| the one observer of a ticket save | `ticket_flow.py:147` (`TicketFlow`), `:159` (`changed`) |
| one lock order | `contracts.py:30` (`LOCK_ORDER`), `ticket_flow.py:168` and `:554` |
| rules, clocks (hard: a fault fails the save) | `ticket_flow.py:169-176` |
| escalations and rating (soft: savepoint, recorded fault) | `ticket_flow.py:749`, `:856`, `:917-925` |
| wake time | `ticket_flow.py:185` |
| timed work and bulk rerun | `due.py:52` (`run_due`), `:316` (`rerun_rules_each`) |
| report row sources | `reads.py:51`, `:124`, `:159`, `:258` |
| what the application supplies | `contracts.py:337-405` |

It declares no table, schema or migration (`manifest.py`).

## Not established

- That the package's behaviour matches Sub's case by case. Its tests are its
  own; no Sub test was carried over or run against it.
- That any product has run it. No module or app outside the package imports it.
- The size of the Sub code that would be removed.
