"""The module keeps the clock rows today's Sub code keeps for projects and
tasks. `saved/sub_real_project_task.json` came from running Sub's own
`_sync_project_sla_clock` / `_sync_task_sla_clock` (see
`saved/generate_sub_real.py.txt`); nothing here was written from reading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from clock_support import RES, at, policy, subject
from dotmac_response_obligations import (
    ClockFacts,
    ClockStatus,
    change_due,
    clock_history,
    finish_clock,
    start_clock,
    start_round,
)
from dotmac_response_obligations import StartClock

CASES = json.loads((Path(__file__).parent / "saved/sub_real_project_task.json").read_text())["cases"]
KINDS = {"project": "project", "task": "project_task"}
DONE = {ClockStatus.MET, ClockStatus.BREACHED}


def _hours(value):
    return None if value is None else (value - at(0)).total_seconds() / 3600


def _rows(db, scope, sub):
    return [
        {
            "status": "completed" if h.status in DONE else "running",
            "due_h": _hours(h.due_at),
            "started_h": _hours(h.started_at),
            "completed_h": _hours(h.settled_at),
        }
        for h in clock_history(db, scope=scope, subject=sub)
    ]


@pytest.mark.parametrize("case", CASES, ids=[f'{c["kind"]}: {c["name"]}' for c in CASES])
def test_the_module_keeps_the_rows_sub_keeps(db, scope, case) -> None:
    subject_type = KINDS[case["kind"]]
    code = f"{subject_type}-policy"
    policy(db, scope, code=code, subject_type=subject_type, match_order=("typed",), typed_due_past_counts=True)
    sub = subject("X", subject_type)
    n = 0
    for step, expected in zip(case["steps"], case["today"], strict=True):
        op = step["op"]
        if op == "set":
            if step["due_h"] is not None:
                if not clock_history(db, scope=scope, subject=sub):
                    n += 1
                    start_clock(db, scope=scope, command=StartClock(
                        policy_code=code, subject_reference="X", kind=RES, started_at=at(0),
                        dedup_key=f"k{n}", facts=ClockFacts(), due_at=at(step["due_h"]),
                    ))
                else:
                    change_due(db, scope=scope, subject=sub, kind=RES, due_at=at(step["due_h"]), at=at(step["h"]), actor_reference="u")
        elif op == "finish":
            finish_clock(db, scope=scope, subject=sub, kind=RES, at=at(step["h"]))
        else:
            start_round(db, scope=scope, subject=sub, kind=RES, at=at(step["h"]), facts=ClockFacts(due_at=at(step["due_h"])))
        assert _rows(db, scope, sub) == expected, (case["name"], step)
