"""A payslip keeps what it was worked out with, and the share of pay that
deductions and instalments may take."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from dotmac_payroll import month_figures, pay, service
from dotmac_payroll.models import EmployeePayAssignment, PayrollRun
from dotmac_payroll.ports import MonthFacts
from dotmac_payroll.records import ComponentSource, Payslip, PayslipTerms
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_final_pay as road

_MONEY = road._MONEY
_final, _lent, _lines = road._final, road._lent, road._lines
_ordinary_month_posted, _paid_person = road._ordinary_month_posted, road._paid_person
chosen, db = road.chosen, road.db


def _slips(db: Session) -> list[Payslip]:
    return list(db.scalars(select(Payslip)))


def test_a_final_pay_worked_out_again_is_line_by_line_what_it_paid(
    db: Session,
) -> None:
    tenant, person = _paid_person(db)
    _lent(db, tenant, person, 5000)
    _final(db, tenant, person)
    (slip,) = _slips(db)
    assert pay.not_as_paid(db, tenant.id, slip) == ""


def test_a_top_up_and_the_month_under_it_are_both_as_paid(db: Session) -> None:
    tenant, person = _paid_person(db)
    _ordinary_month_posted(db, tenant, person)
    _final(db, tenant, person)
    assert [pay.not_as_paid(db, tenant.id, slip) for slip in _slips(db)] == ["", ""]


def test_what_changes_later_changes_nothing_of_the_payslip(db: Session) -> None:
    tenant, person = _paid_person(db)
    _final(db, tenant, person)
    (slip,) = _slips(db)
    for source in db.scalars(select(ComponentSource)):
        source.ended_on = date(2030, 1, 2)
    db.flush()
    assert pay.not_as_paid(db, tenant.id, slip) == ""


def test_a_payslip_that_kept_nothing_is_named(db: Session) -> None:
    tenant, person = _paid_person(db)
    _final(db, tenant, person)
    (slip,) = _slips(db)
    db.delete(db.scalar(select(PayslipTerms)))
    db.flush()
    assert "did not keep" in pay.not_as_paid(db, tenant.id, slip)


def test_one_person_with_pay_to_correct_and_no_tax_rate_does_not_stop_the_run(
    db: Session,
) -> None:
    tenant, person = _paid_person(db)
    other = str(uuid4())
    held = db.scalar(select(EmployeePayAssignment))
    service.assign_employee_pay_structure(
        db,
        tenant_id=tenant.id,
        employee_ref=other,
        revision_id=held.revision_id,
        effective_from=date(2030, 1, 1),
        effective_to=None,
        source_ref="made-up-too",
        source_version="1",
    )
    loan = _lent(db, tenant, person, 100)
    loan.over_gross = Decimal(100)
    loan.first_day = date(2030, 6, 1)
    db.flush()
    made = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="made-up-both",
        period_start=date(2030, 6, 1),
        period_end=date(2030, 6, 30),
        currency=_MONEY,
    )
    assert db.get(PayrollRun, made.run_id) is not None
    assert made.made == 1
    assert [ref for ref, _ in made.refused] == [person]
    assert "marked as tax" in made.refused[0][1]


def test_hours_noted_since_differ_from_what_the_payslip_used() -> None:
    used = {
        "counted": Decimal(30),
        "absent": Decimal(0),
        "unpaid": Decimal(0),
        "hours": Decimal(100),
    }
    now = MonthFacts(30, Decimal(30), Decimal(0), Decimal(0), Decimal(108), "")
    assert month_figures.differs(used, now)
