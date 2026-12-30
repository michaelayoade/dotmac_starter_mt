"""The month's run drafted by itself: off unless the company sets a day."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import draft_job
from dotmac_payroll.settings import DRAFT_DAY, SECOND_PERSON

_NOW = datetime(2026, 3, 25, tzinfo=UTC)
_TOLD: list[str] = []


def _settings(monkeypatch, **held) -> None:
    said = {DRAFT_DAY.key: 0, SECOND_PERSON.key: False, **held}
    monkeypatch.setattr(draft_job, "resolve", lambda db, spec, **k: said[spec.key])
    monkeypatch.setattr(draft_job, "company_day", lambda *a: _NOW.date())
    monkeypatch.setattr(draft_job, "_tell", lambda db, t, said, now: _TOLD.append(said))
    _TOLD.clear()


def test_nothing_is_drafted_until_a_day_is_set(monkeypatch) -> None:
    assert DRAFT_DAY.default == 0
    _settings(monkeypatch)
    assert draft_job.draft_month(None, uuid4(), _NOW) == ""


def test_nothing_before_the_day(monkeypatch) -> None:
    _settings(monkeypatch, **{DRAFT_DAY.key: 26})
    assert draft_job.draft_month(None, uuid4(), _NOW) == ""


@pytest.mark.parametrize("second", [False, True])
def test_a_draft_says_when_two_people_must_look(monkeypatch, second) -> None:
    _settings(monkeypatch, **{DRAFT_DAY.key: 25, SECOND_PERSON.key: second})
    monkeypatch.setattr(
        draft_job,
        "_has_the_month",
        stand_in(draft_job._has_the_month, lambda *a: False),
    )
    monkeypatch.setattr(draft_job, "company_currency", lambda *a: "NGN")
    monkeypatch.setattr(
        draft_job.pay,
        "propose_run",
        stand_in(
            draft_job.pay.propose_run,
            lambda db, **k: SimpleNamespace(made=2, refused=()),
        ),
    )
    db = SimpleNamespace(scalar=lambda q: None, begin_nested=nullcontext)
    said = draft_job.draft_month(db, uuid4(), _NOW)
    assert said.startswith("drafted Pay 2026-03: 2 payslips")
    assert ("another approves" in said) is second
    assert _TOLD == [said]


def test_the_month_is_the_calendar_month() -> None:
    assert draft_job.month_of(date(2028, 2, 9)) == (
        date(2028, 2, 1),
        date(2028, 2, 29),
    )
