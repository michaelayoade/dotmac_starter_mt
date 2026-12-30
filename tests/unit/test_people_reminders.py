"""Reminders for an overdue joining task and a case not yet answered (not run)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import staff_dates
from dotmac_projects import checklists


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(staff_dates, "company_day", lambda db, tenant, at: at.date())
    monkeypatch.setattr(checklists, "company_day", lambda db, tenant, at: at.date())


def test_an_overdue_task_is_told_once_for_the_largest_step_reached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 3, 20, 12, tzinfo=UTC)
    task = SimpleNamespace(
        id=uuid4(),
        assignee_id=uuid4(),
        title="Hand out a laptop",
        due_at=now - timedelta(days=9),
    )
    db = SimpleNamespace(
        execute=lambda query: SimpleNamespace(all=lambda: [(task, "Ada Obi")])
    )
    sent: list[str] = []
    monkeypatch.setattr(checklists, "resolve", lambda *a, **k: "1,7,14")
    monkeypatch.setattr(
        checklists,
        "raise_notice",
        stand_in(
            checklists.raise_notice, lambda db, tenant, code, **k: sent.append(k["key"])
        ),
    )
    checklists.remind_overdue(db, uuid4(), now)
    assert len(sent) == 1 and sent[0].endswith(":7")


def test_an_answer_still_awaited_is_told_before_the_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened = datetime(2026, 3, 2, 9, tzinfo=UTC)
    case = SimpleNamespace(id=uuid4(), employee_id=uuid4(), opened_at=opened)
    told: list[tuple[str, date]] = []
    say = SimpleNamespace(
        tell=lambda notice, employee, key, day: told.append((notice.code, day))
    )
    monkeypatch.setattr(staff_dates, "birthdays", lambda: None)
    monkeypatch.setattr(staff_dates, "resolve", lambda *a, **k: 5)
    monkeypatch.setattr(
        staff_dates,
        "_days",
        lambda db, tenant, code: (2,) if code == "case_reminder" else (),
    )
    monkeypatch.setattr(staff_dates, "_unanswered", lambda *a: [case])
    monkeypatch.setattr(staff_dates, "_staff", lambda *a: [SimpleNamespace()])
    staff_dates._tell_day(None, uuid4(), date(2026, 3, 5), say)
    assert told == [("people.case_answer_due", date(2026, 3, 7))]
