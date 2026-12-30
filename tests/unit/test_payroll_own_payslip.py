# ruff: noqa: F811
"""One thing each that "My payslips" did, now on the own record. Not yet run."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel.datasets import OWN
from dotmac_payroll.amounts import own_payslip
from dotmac_payroll.manifest import module
from dotmac_payroll.records import Payslip
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_payroll_final_pay import (  # noqa: F401
    _as_an_action,
    _ordinary_month_posted,
    _paid_person,
    chosen,
    db,
)

_SHOWN = next(s for s in Payslip.__kind__.shown if s.audience == OWN)


def _own(db: Session):
    tenant, person = _paid_person(db)
    _ordinary_month_posted(db, tenant, person)
    slip = db.scalars(select(Payslip).where(Payslip.employee_ref == person)).one()
    return slip, own_payslip(SimpleNamespace(db=db, tenant_id=tenant.id), slip.id)


def test_only_the_persons_own_and_only_once_posted() -> None:
    assert _SHOWN.account == "employee_ref"
    assert _SHOWN.only == (("released", ("yes",)),)


def test_the_period_and_whether_it_was_reversed() -> None:
    assert _SHOWN.fields == ("period_start", "period_end", "status")


def test_the_days_note_and_the_totals_with_what_was_paid(db: Session) -> None:
    slip, shown = _own(db)
    figures = dict(shown.figures)
    assert figures["Days"] == slip.days_note
    assert set(figures) == {"Days", "Gross", "Deductions", "Net", "Paid"}
    assert figures["Paid"].startswith("0.00 ")


def test_each_line_with_its_kind_and_amount(db: Session) -> None:
    _, shown = _own(db)
    (table,) = shown.tables
    assert table.columns == ("Line", "Kind", "Amount")
    assert table.rows and all(len(row) == 3 for row in table.rows)


def test_the_pdf_on_the_own_record_under_the_own_right() -> None:
    assert _SHOWN.actions == ("pdf",)
    kind = Payslip.__kind__
    assert kind.audience_right(OWN, "pdf") in {p.code for p in module.permissions}
    pdf = next(a for a in kind.lifecycle.actions if a.code == "pdf")
    assert pdf.from_states == ("made",)  # none for a reversed one
