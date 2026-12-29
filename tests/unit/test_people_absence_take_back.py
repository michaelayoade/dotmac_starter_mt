"""A confirmed absence is taken back with the day it wrote (not run)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_people import planning
from dotmac_people.records import AbsenceProposal


def test_only_the_day_it_wrote_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planning, "_not_one_of", lambda *a: None)
    noted = SimpleNamespace()
    gone: list[object] = []
    db = SimpleNamespace(scalar=lambda query: noted, delete=gone.append)
    row = SimpleNamespace(tenant_id=uuid4(), employee_id=uuid4(), on_day=date.today())
    planning._unconfirm(db, row, None, uuid4())
    assert gone == [noted]
    steps = AbsenceProposal.__kind__.lifecycle.actions
    assert {step.code: step.undone_by for step in steps}["confirm"] == "take_back"
