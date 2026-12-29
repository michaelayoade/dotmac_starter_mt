""" "Choose by rules" goes on to the next person who fits. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_work_orders import planning
from dotmac_workforce.assignment_rules import passed_over
from dotmac_workforce.candidates import WorkforceCandidates
from dotmac_workforce.contracts import Candidate


def test_a_refused_member_is_not_available_and_leave_is_not_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    away, unskilled, fits = uuid4(), uuid4(), uuid4()
    words = {away: ["away then"], unskilled: ["lacks fibre"], fits: []}
    monkeypatch.setattr(
        planning,
        "crew",
        lambda: SimpleNamespace(against=lambda db, visit, person: words[person]),
    )
    monkeypatch.setattr(
        WorkforceCandidates,
        "members",
        lambda self, db, scope, team: [Candidate(p, True, 1) for p in words],
    )
    monkeypatch.setattr(
        WorkforceCandidates, "unusable", lambda self, db, scope, team: []
    )
    port = planning._Crewed(None, None)  # type: ignore[arg-type]
    team = uuid4()
    found: Any = port.members(None, None, team)  # type: ignore[arg-type]
    assert [c.available for c in found] == [False, False, True]
    said = dict(port.unusable(None, None, team))  # type: ignore[arg-type]
    assert said == {str(away): "not available", str(unskilled): "lacks fibre"}


def test_the_history_says_each_person_passed_over_once() -> None:
    one, two = uuid4(), uuid4()
    trace = [
        {
            "candidates": [{"person_id": str(one), "excluded": "unavailable"}],
            "notes": [f"unusable_member:{one}:not on a shift then"],
        },
        {"notes": [f"skipped_person:{two}:left", "unusable_member:x:y"]},
    ]
    assert passed_over(trace) == {one: "not on a shift then", two: "not available"}
