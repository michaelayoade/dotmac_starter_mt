"""Days given back after the payslip was posted: paid once, on its own line."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_payroll import differences, month_figures, pay
from dotmac_payroll.models import PayrollRun
from dotmac_payroll.ports import DAYS_SOURCES, DaysSource, PayDays
from dotmac_payroll.records import PayDifference, Payslip
from dotmac_payroll.settings import DIFFERENCE_MONTHS
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_final_pay as road

chosen, db, _as_an_action = road.chosen, road.db, road._as_an_action


class _Days:
    """June was paid at half; later an approved change says it was whole."""

    def __init__(self) -> None:
        self.june = Decimal("0.5")
        self.named: tuple[tuple[str, object, str], ...] = ()

    def source(self) -> DaysSource:
        def days(db, tenant, ref, first: date, last: date) -> PayDays:
            part = self.june if first.month == 6 else Decimal(1)
            return PayDays(part, f"part {part}", counted=30)

        def changes(db, tenant, ref, first: date, last: date, since):
            return self.named if first.month == 6 else ()

        return DaysSource("made-up", days, changes=changes)


@pytest.fixture
def days(db: Session, monkeypatch: pytest.MonkeyPatch) -> _Days:
    held, before = _Days(), pay._one
    monkeypatch.setattr(
        pay,
        "_one",
        lambda point, what: held.source()
        if point == DAYS_SOURCES
        else before(point, what),
    )
    monkeypatch.setattr(pay, "active_contributions", lambda point: ())
    monkeypatch.setattr(differences, "resolve", pay.resolve)
    monkeypatch.setattr(month_figures, "resolve", pay.resolve)
    return held


def _month(db: Session, tenant, person: str, month: int, ref: str):
    return pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref=ref,
        period_start=date(2030, month, 1),
        period_end=date(2030, month, 30 if month != 7 else 31),
        currency=road._MONEY,
        only=(person,),
    )


def _posted(db: Session, made) -> None:
    db.get(PayrollRun, made.run_id).status = "finalized"
    db.flush()


def _june_paid_half(db: Session):
    tenant, person = road._paid_person(db)
    _posted(db, _month(db, tenant, person, 6, "june"))
    return tenant, person


def _given_back(days: _Days) -> None:
    days.june = Decimal(1)
    days.named = (("leave", uuid4(), "unpaid leave cancelled"),)


def test_the_next_pay_brings_the_days_once(db: Session, days: _Days) -> None:
    tenant, person = _june_paid_half(db)
    _given_back(days)
    july = _month(db, tenant, person, 7, "july")
    assert road._lines(db, july.run_id)["basic"] == 1500
    (row,) = db.scalars(select(PayDifference))
    assert [Decimal(line[4]) for line in row.lines] == [500]
    _posted(db, july)
    august = _month(db, tenant, person, 8, "august")
    assert road._lines(db, august.run_id)["basic"] == 1000


def test_without_a_named_change_it_is_said_and_not_paid(
    db: Session, days: _Days
) -> None:
    tenant, person = _june_paid_half(db)
    days.june = Decimal(1)
    july = _month(db, tenant, person, 7, "july")
    assert road._lines(db, july.run_id)["basic"] == 1000
    slip = db.scalar(select(Payslip).where(Payslip.run_id == july.run_id))
    assert "difference for June 2030 not paid" in slip.days_note


def test_less_than_was_paid_is_said_and_nothing_is_taken(
    db: Session, days: _Days
) -> None:
    tenant, person = _june_paid_half(db)
    days.june = Decimal("0.25")
    days.named = (("leave", uuid4(), "unpaid leave approved"),)
    july = _month(db, tenant, person, 7, "july")
    assert road._lines(db, july.run_id)["basic"] == 1000
    assert not db.scalars(select(PayDifference)).all()


def test_a_run_that_would_pay_it_twice_is_not_posted(db: Session, days: _Days) -> None:
    tenant, person = _june_paid_half(db)
    _given_back(days)
    july = _month(db, tenant, person, 7, "july")
    august = _month(db, tenant, person, 8, "august")
    _posted(db, july)
    assert differences.too_much(db, tenant.id, august.run_id, days.source())


def test_the_month_is_not_reversed_under_a_difference(db: Session, days: _Days) -> None:
    tenant, person = _june_paid_half(db)
    june = db.scalar(select(Payslip))
    _given_back(days)
    _posted(db, _month(db, tenant, person, 7, "july"))
    with pytest.raises(pay.Refused, match="paid a difference"):
        pay.reverse_payslip(
            db, tenant_id=tenant.id, actor=uuid4(), payslip_id=june.id, reason="x"
        )


def test_on_paper_only_the_corrected_month_is_named(db: Session, days: _Days) -> None:
    tenant, person = _june_paid_half(db)
    _given_back(days)
    july = _month(db, tenant, person, 7, "july")
    slip = db.scalar(select(Payslip).where(Payslip.run_id == july.run_id))
    paper, _ = differences.shown(db, tenant.id, slip.id, paper=True)
    own, _ = differences.shown(db, tenant.id, slip.id)
    assert [name for name, _, _ in paper] == ["Correction for June 2030"]
    assert "unpaid leave cancelled" in own[0][0]


def test_a_payslip_of_part_of_the_month_stops_the_difference(
    db: Session, days: _Days
) -> None:
    """D-921: 1 to 15 June paid, then a final pay for the whole month."""
    tenant, person = road._paid_person(db)
    half = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="june-half",
        period_start=date(2030, 6, 1),
        period_end=date(2030, 6, 15),
        currency=road._MONEY,
        only=(person,),
    )
    _posted(db, half)
    days.june = Decimal("0.75")
    final = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="june-final",
        period_start=date(2030, 6, 1),
        period_end=date(2030, 6, 30),
        currency=road._MONEY,
        only=(person,),
        final_day=date(2030, 6, 30),
    )
    _posted(db, final)
    _given_back(days)
    july = _month(db, tenant, person, 7, "july")
    assert road._lines(db, july.run_id)["basic"] == 1000
    assert not db.scalars(select(PayDifference)).all()
    slip = db.scalar(select(Payslip).where(Payslip.run_id == july.run_id))
    assert slip.days_note.count("another payslip paid days") == 1


def test_a_month_past_the_setting_is_said_once(
    db: Session, days: _Days, chosen: dict[str, object]
) -> None:
    """D-922: said on the first payslip after it passed, then never read."""
    chosen[DIFFERENCE_MONTHS.key] = 1
    tenant, person = _june_paid_half(db)
    _posted(db, _month(db, tenant, person, 7, "july"))
    _given_back(days)
    notes = []
    for month, ref in ((8, "august"), (9, "september")):
        made = _month(db, tenant, person, month, ref)
        _posted(db, made)
        notes.append(
            db.scalar(select(Payslip).where(Payslip.run_id == made.run_id)).days_note
        )
    assert "older than 1 months" in notes[0]
    assert "June 2030" not in notes[1]
    assert not db.scalars(select(PayDifference)).all()


def test_changed_paid_days_are_said_until_they_are_paid(
    db: Session, days: _Days
) -> None:
    tenant, person = _june_paid_half(db)
    june = (date(2030, 6, 1), date(2030, 6, 30))
    said = differences.paid_days_since
    assert said(db, tenant.id, person, *june, days.source()) == ""
    _given_back(days)
    assert said(db, tenant.id, person, *june, days.source()) == (
        "paid days now 30 of 30"
    )
    _posted(db, _month(db, tenant, person, 7, "july"))
    assert said(db, tenant.id, person, *june, days.source()) == ""


def test_the_paid_periods_of_some_days(db: Session, days: _Days) -> None:
    tenant, person = _june_paid_half(db)
    found = differences.paid_months(
        db, tenant.id, person, date(2030, 6, 30), date(2030, 7, 4)
    )
    assert found == [(date(2030, 6, 1), date(2030, 6, 30))]
