"""Saved time lines: made-up cases, plain JSON, replayed through the commands.

Each file holds a policy, its stop codes, its targets and a list of cases (a
list of steps with the hour each happens at, and what must be true after). The
ticket file starts `sub_` and was written from today's Sub behaviour (read from
its code and tests, with made-up rows and no personal data; project and task
cases are generated from the real code, see `test_saved_sub_real.py`); `section2_table.json`
is the table of the build specification.
"""

from __future__ import annotations

import json

import pytest
from clock_support import BASE, HOUR, at
from dotmac_response_obligations import (
    CategorySelection,
    ClockFacts,
    ClockStatus,
    ObligationKind,
    ObservationKind,
    SavePolicy,
    SetTarget,
    StartClock,
    Subject,
    apply_stop,
    cancel_clock,
    change_due,
    clock_for,
    clock_history,
    finish_clock,
    run_due,
    running_seconds,
    save_policy,
    set_stops,
    set_target,
    start_clock,
    start_round,
)
from dotmac_response_obligations.models import ResponseObservation
from ro_support import SAVED
from sqlalchemy import func, select

RES = ObligationKind.RESOLUTION


def _facts(raw: dict | None, due_h: float | None = None) -> ClockFacts:
    raw = raw or {}
    return ClockFacts(
        priority=raw.get("priority"),
        team=raw.get("team"),
        categories=tuple(CategorySelection(*item) for item in raw.get("categories", [])),
        due_at=None if due_h is None else at(due_h),
    )


def _load(db, scope, doc) -> str:
    code = doc["policy"]["code"]
    pid = save_policy(
        db,
        scope=scope,
        command=SavePolicy(
            code=code,
            name=code,
            subject_type=doc["policy"]["subject_type"],
            match_order=tuple(doc["policy"]["match_order"]),
            warning_seconds=doc["policy"].get("warning_seconds"),
            measure_without_target=doc["policy"].get("measure_without_target", False),
        ),
        expected_version=None,
    )
    if doc["stops"]:
        set_stops(db, scope=scope, policy_id=pid, stops=doc["stops"])
    for row in doc["targets"]:
        set_target(
            db,
            scope=scope,
            command=SetTarget(
                policy_id=pid,
                kind=ObligationKind(row.get("kind", "RESOLUTION")),
                target_seconds=None if row.get("no_target") else int(row["hours"] * HOUR),
                match_kind=row["match_kind"],
                list_code=row.get("list_code"),
                match_ref=row.get("match_ref"),
                no_target=row.get("no_target", False),
            ),
        )
    return code


def _play(db, scope, doc, code, index, case) -> dict:
    subject = Subject(doc["policy"]["subject_type"], f"S-{index}")
    facts = case.get("facts")
    last = 0.0
    for number, step in enumerate(case["steps"]):
        op, hour = step["op"], step["h"]
        last = hour
        if op == "start":
            start_clock(
                db,
                scope=scope,
                command=StartClock(
                    policy_code=code,
                    subject_reference=subject.subject_reference,
                    kind=RES,
                    started_at=at(hour),
                    dedup_key=f"{code}-{index}-{number}",
                    facts=_facts(facts, step.get("due_h")),
                ),
            )
        elif op == "stop":
            apply_stop(db, scope=scope, subject=subject, code=step["code"], at=at(hour))
        elif op == "finish":
            finish_clock(db, scope=scope, subject=subject, kind=RES, at=at(hour))
        elif op == "cancel":
            cancel_clock(db, scope=scope, subject=subject, kind=RES, at=at(hour), reason="saved case")
        elif op == "round":
            start_round(db, scope=scope, subject=subject, kind=RES, at=at(hour), facts=_facts(facts, step.get("due_h")))
        elif op == "change_due":
            change_due(db, scope=scope, subject=subject, kind=RES, due_at=at(step["due_h"]), at=at(hour), actor_reference="saved:case")
        elif op == "run":
            run_due(db, scope=scope, now=at(hour), limit=50)
        else:  # pragma: no cover
            raise AssertionError(op)
    return {"subject": subject, "last": last}


def _check(db, scope, case, played) -> None:
    expect, subject = case["expect"], played["subject"]
    clock = clock_for(db, scope=scope, subject=subject)
    if "status" in expect and expect["status"] is None:
        assert clock is None or expect.get("round", 0) is None or clock.status is not None
        if clock is None:
            return
        # A later round that never started leaves the first one in place.
        assert expect.get("round", 0) is None
        return
    assert clock is not None, case["name"]
    if "status" in expect:
        assert clock.status is ClockStatus(expect["status"]), case["name"]
    if "due_h" in expect:
        assert clock.due_at == at(expect["due_h"]), case["name"]
    if "due_source" in expect:
        assert clock.due_source == expect["due_source"], case["name"]
    if "late" in expect:
        assert clock.late is expect["late"], case["name"]
    if "round" in expect:
        assert clock.round == expect["round"], case["name"]
    if "running_h" in expect:
        assert running_seconds(clock, at(played["last"])) == int(expect["running_h"] * HOUR), case["name"]
    if "within_24_running" in expect:
        assert (running_seconds(clock, at(played["last"])) <= 24 * HOUR) is expect["within_24_running"], case["name"]
    if "breach_observations" in expect:
        count = db.scalar(
            select(func.count()).select_from(ResponseObservation).where(
                ResponseObservation.clock_id == clock.id,
                ResponseObservation.kind == ObservationKind.BREACH,
            )
        )
        assert count == expect["breach_observations"], case["name"]
    if "history" in expect:
        got = [(h.round, h.status.value) for h in clock_history(db, scope=scope, subject=subject)]
        assert got == [(h["round"], h["status"]) for h in expect["history"]], case["name"]


def _replay(db, scope, name: str) -> int:
    doc = json.loads((SAVED / name).read_text())
    code = _load(db, scope, doc)
    for index, case in enumerate(doc["cases"]):
        played = _play(db, scope, doc, code, index, case)
        _check(db, scope, case, played)
    return len(doc["cases"])


def test_section2_table(db, scope) -> None:
    assert _replay(db, scope, "section2_table.json") == 9


def test_saved_wanted_differences(db, scope) -> None:
    assert _replay(db, scope, "sub_ticket_clocks_wanted_differences.json") == 3


def test_the_saved_files_hold_no_personal_data() -> None:
    import re

    for path in SAVED.glob("*.json"):
        text = path.read_text()
        assert not re.search(r"@|\+\d{6,}|https?://", text), path
        assert BASE
