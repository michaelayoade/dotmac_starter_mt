"""A month's days and hours: which hours count, and figures that pay only once
payroll confirmed them."""

from __future__ import annotations

import importlib
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import month_figures, service
from dotmac_people.settings import HOURS_COUNT


def _at(hour: int) -> datetime:
    return datetime(2026, 3, 2, hour, tzinfo=UTC)


facts = importlib.import_module("dotmac_people.payroll_fact_calls")


@pytest.mark.parametrize(
    ("how", "hours"), [("attended", 10), ("planned", 8), ("within_shift", 7)]
)
def test_which_hours_count_is_the_companys(monkeypatch, how, hours) -> None:
    monkeypatch.setattr(facts, "resolve", lambda db, spec, **k: how)
    monkeypatch.setattr(facts, "company_zone", lambda db, tenant: UTC)
    shift = SimpleNamespace(starts_at=_at(9), ends_at=_at(17))
    db = SimpleNamespace(scalars=lambda query: [shift])
    noted = {date(2026, 3, 2): SimpleNamespace(came_at=_at(6), left_at=_at(16))}
    found = facts._hours(
        db, uuid4(), uuid4(), noted, set(), date(2026, 3, 1), date(2026, 3, 31)
    )
    assert found == Decimal(hours)
    assert HOURS_COUNT.default == "attended"


@pytest.mark.parametrize(
    ("row", "linked", "said"),
    [
        (None, uuid4(), "reopened"),
        (SimpleNamespace(payslip_id=None, status="confirmed"), None, "confirmed after"),
    ],
)
def test_posting_refuses_figures_that_moved(monkeypatch, row, linked, said) -> None:
    slip = SimpleNamespace(
        id=uuid4(),
        employee_ref="made-up",
        period_start=date(2026, 3, 1),
        period_end=date(2026, 3, 31),
    )
    monkeypatch.setattr(
        month_figures, "confirmed", stand_in(month_figures.confirmed, lambda *a: row)
    )
    monkeypatch.setattr(
        month_figures, "counts", stand_in(month_figures.counts, lambda *a: True)
    )
    db = SimpleNamespace(
        scalars=lambda query: SimpleNamespace(all=lambda: [slip]),
        scalar=lambda query: linked,
        flush=lambda: None,
    )
    with pytest.raises(service.PayrollRuleViolation, match=said):
        month_figures.mark_used(db, uuid4(), uuid4())


def test_a_planned_shift_of_an_absent_day_is_no_hour(monkeypatch) -> None:
    monkeypatch.setattr(facts, "resolve", lambda db, spec, **k: "planned")
    monkeypatch.setattr(facts, "company_zone", lambda db, tenant: UTC)
    shift = SimpleNamespace(starts_at=_at(9), ends_at=_at(17))
    db = SimpleNamespace(scalars=lambda query: [shift])
    found = facts._hours(
        db,
        uuid4(),
        uuid4(),
        {},
        {date(2026, 3, 2)},
        date(2026, 3, 1),
        date(2026, 3, 31),
    )
    assert found == Decimal(0)
