"""E70: hours against the estimate, and a passed deadline told once."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_projects import notices
from dotmac_projects.records import hours_said


@pytest.mark.parametrize(
    ("done", "planned", "said"),
    [
        ("12", 40, "12.00 of 40 h (30%)"),
        ("50", 40, "50.00 of 40 h (125%)"),
        ("3", 0, "3.00 h"),
        ("0", 0, ""),
    ],
)
def test_hours_against_the_estimate(done: str, planned: int, said: str) -> None:
    assert hours_said(Decimal(done), planned) == said


def test_off_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        notices, "_setting", stand_in(notices._setting, lambda *a: False)
    )
    assert notices.tell_late(None, uuid4(), datetime.now(UTC)) == 0  # type: ignore[arg-type]


def test_the_holder_is_told_else_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2027, 1, 6, tzinfo=UTC)
    holder, owner = uuid4(), uuid4()
    task = {"id": uuid4(), "project_id": uuid4(), "title": "t", "due_at": now}
    rows = {
        notices.ProjectTask: [
            SimpleNamespace(assignee_id=holder, **task),
            SimpleNamespace(assignee_id=None, **task),
        ],
        notices.Project: [],
    }
    told: list[object] = []
    monkeypatch.setattr(
        notices,
        "_setting",
        lambda db, tenant, spec: True if spec is notices.TELL_DEADLINES else 7,
    )
    monkeypatch.setattr(
        notices,
        "_late",
        stand_in(notices._late, lambda db, tenant, model, *a: rows[model]),
    )
    monkeypatch.setattr(notices, "company_day", lambda db, tenant, moment: moment)
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(
            notices.raise_notice,
            lambda *a, audiences, **k: told.extend(audiences["staff"]),
        ),
    )
    db = SimpleNamespace(get=lambda model, key: SimpleNamespace(owner_id=owner))
    assert notices.tell_late(db, uuid4(), now) == 2  # type: ignore[arg-type]
    assert told == [holder, owner]


def test_a_task_of_a_project_that_is_over_is_not_late() -> None:
    now = datetime(2027, 1, 6, tzinfo=UTC)
    tasks = str(notices.late_of(uuid4(), notices.ProjectTask, now, now))
    assert "project_id IS NULL OR" in tasks
    assert "projects.is_active IS true" in tasks
    projects = str(notices.late_of(uuid4(), notices.Project, now, now))
    assert "project_id" not in projects
