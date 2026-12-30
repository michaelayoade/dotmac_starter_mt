"""A payslip worked out on days that are no longer theirs (not run)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_payroll import pay


def _sources(monkeypatch: pytest.MonkeyPatch, note: str, leaving: date | None):
    monkeypatch.setattr(
        pay,
        "_one",
        lambda point, what: SimpleNamespace(
            days=lambda *args: SimpleNamespace(note=note)
        ),
    )
    monkeypatch.setattr(
        pay,
        "active_contributions",
        lambda point: (SimpleNamespace(leaving=lambda *args: leaving),),
    )


def _slip(final: date | None):
    return SimpleNamespace(
        employee_ref=str(uuid4()),
        period_start=date(2027, 3, 1),
        period_end=date(2027, 3, 31),
        final_day=final,
        days_note="31 calendar days; employed 20; unused leave: 2 days",
    )


def test_the_same_days_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    _sources(monkeypatch, "31 calendar days; employed 20", date(2027, 3, 20))
    assert pay.days_now(None, uuid4(), _slip(date(2027, 3, 20))) == ""


def test_a_moved_or_taken_back_ending_shows(monkeypatch: pytest.MonkeyPatch) -> None:
    _sources(monkeypatch, "31 calendar days; employed 31", None)
    assert "not set" in pay.days_now(None, uuid4(), _slip(date(2027, 3, 20)))
    assert pay.days_now(None, uuid4(), _slip(None))
