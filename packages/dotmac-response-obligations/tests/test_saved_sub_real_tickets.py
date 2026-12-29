"""The module against what today's Sub ticket clock code DID (not what it was
read to do). `saved/sub_real_ticket_clocks.json` was made by running
`create_sla_clock_for_ticket`, `update_sla_clocks_for_status_change` and
`check_sla_breaches` (see `saved/generate_sub_ticket_clocks.py.txt`).

Compared: the clock rows (status, start, due, finish, late mark, priority) after
every step. NOT compared, and named so it is not mistaken for proof: Sub's
separate breach rows and their open/acknowledged/resolved states (the module
keeps one late observation, no states), and a reopen: Sub keeps the FINISHED
clock and the reopened ticket has none, while the module can start a new round;
here the reopen step does nothing, as in Sub, so that case shows Sub's gap, not
the module's behaviour."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from clock_support import HOUR, RES, at, policy, subject
from dotmac_response_obligations import (
    CategorySelection,
    ClockFacts,
    ClockStatus,
    SetTarget,
    StartClock,
    clock_history,
    finish_clock,
    run_due,
    set_target,
    start_clock,
)

DOC = json.loads((Path(__file__).parent / "saved/sub_real_ticket_clocks.json").read_text())
CASES = DOC["cases"]
ACTIVE = {"new", "open", "pending", "lastmile_rerun", "waiting_on_customer", "on_hold", "site_under_construction"}
FINISHING = {"closed", "canceled", "pending_confirmation"}

def _hours(value):
    return None if value is None else (value - at(0)).total_seconds() / 3600


def _rows(db, scope, sub):
    out = []
    for h in clock_history(db, scope=scope, subject=sub):
        finished = h.settled_at is not None
        out.append({
            "status": "completed" if finished and h.breached_at is None else
                      "completed" if finished else
                      "breached" if h.breached_at is not None else "running",
            "started_h": _hours(h.started_at), "due_h": _hours(h.due_at),
            "completed_h": _hours(h.settled_at), "breached_h": _hours(h.breached_at),
            "priority": h.priority,
        })
    return out


def _load(db, scope):
    pid = policy(db, scope, code="ticket-resolution", match_order=("category", "typed", "priority"))
    set_target(db, scope=scope, command=SetTarget(policy_id=pid, kind=RES, target_seconds=8 * HOUR, match_kind="category", list_code="type", match_ref="outage"))
    for word, hours in DOC["targets"]["priority_hours"].items():
        set_target(db, scope=scope, command=SetTarget(policy_id=pid, kind=RES, target_seconds=hours * HOUR, match_kind="priority", match_ref=word))
    return "ticket-resolution"


@pytest.mark.parametrize("case", CASES, ids=[c["name"][:70] for c in CASES])
def test_the_module_keeps_the_rows_sub_keeps(db, scope, case) -> None:
    code = _load(db, scope)
    sub = subject("X", "ticket")
    ticket = case["ticket"]
    status = ticket.get("status", "open")
    facts = ClockFacts(
        priority=ticket["priority"],
        categories=((CategorySelection("type", ticket["ticket_type"].strip().lower()),) if ticket.get("ticket_type") else ()),
        due_at=None if "due_h" not in ticket else at(ticket["due_h"]),
    )
    started = at(ticket.get("created_h", 0))
    got = []
    for n, (step, expected) in enumerate(zip(case["steps"], case["today"], strict=True)):
        if step["op"] == "create":
            if status in ACTIVE and not clock_history(db, scope=scope, subject=sub):
                start_clock(db, scope=scope, command=StartClock(
                    policy_code=code, subject_reference="X", kind=RES, started_at=started,
                    dedup_key="k", facts=facts))
        elif step["op"] == "check":
            run_due(db, scope=scope, now=at(step["h"]), limit=10)
        else:
            status = step["to"]
            if status in FINISHING:
                finish_clock(db, scope=scope, subject=sub, kind=RES, at=at(step["h"]), reason=status)
        got.append(_rows(db, scope, sub))
    today = [[
        {k: v for k, v in c.items()} for c in step["clocks"]
    ] for step in case["today"]]
    assert got == today
