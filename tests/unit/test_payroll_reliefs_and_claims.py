"""Rates with reliefs, unfilled tables, and money taken back. Made-up figures."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import books, pay
from dotmac_payroll.models import PayrollRun
from dotmac_payroll.records import Loan, PayRate, PayRateBand, PayRelief, Payslip
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@pytest.fixture(autouse=True)
def _as_an_action() -> Iterator[None]:
    """A status changes by its actions only. These tests are of the functions
    the actions run, so the command road is stood in for."""
    tables = [PayrollRun.__table__, Loan.__table__, Payslip.__table__]
    with _steps_by_action(tables, tables):
        yield


_FIRST = date(2030, 1, 1)
_LINES = (("basic", "earning", Decimal(1000)),)


class _Booked:
    """Stands in for the ledger: keeps nothing, refuses nothing."""

    def book(self, db, **kwargs):
        return "made-up"

    def reverse(self, db, **kwargs):
        return "made-up"


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payroll": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.schema == "mod_payroll" or table.name == "tenants"
        ],
    )
    monkeypatch.setattr(
        pay, "_record", stand_in(pay._record, lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(pay, "resolve", lambda db, spec, **kwargs: spec.default)
    monkeypatch.setattr(books, "bound_ledger", _Booked)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _rate(db: Session, *, takes_reliefs: bool, bands: bool = True) -> PayRate:
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    rate = PayRate(
        tenant_id=tenant.id,
        code="made_up",
        from_day=_FIRST,
        method="bands",
        periods_a_year=12,
        takes_reliefs=takes_reliefs,
    )
    db.add(rate)
    if bands:
        db.add(
            PayRateBand(
                tenant_id=tenant.id,
                rate_code="made_up",
                from_day=_FIRST,
                percent=Decimal(10),
            )
        )
    db.flush()
    return rate


def _relief(db: Session, rate: PayRate, method: str) -> None:
    db.add(
        PayRelief(
            tenant_id=rate.tenant_id,
            rate_code=rate.code,
            from_day=_FIRST,
            name=method,
            method=method,
            amount=Decimal(2000),
            percent=Decimal(10),
        )
    )
    db.flush()


@pytest.mark.parametrize(("method", "tax"), [("higher", 83), ("lower", 90)])
def test_a_relief_takes_the_higher_or_lower(db: Session, method: str, tax: int) -> None:
    # A year's base of 12000; the fixed relief is 2000, the share 1200.
    rate = _rate(db, takes_reliefs=True)
    _relief(db, rate, method)
    assert round(pay.apply_rate(db, rate, _LINES)) == tax


@pytest.mark.parametrize(("takes", "bands"), [(True, True), (False, False)])
def test_an_empty_table_refuses_and_says_so(
    db: Session, takes: bool, bands: bool
) -> None:
    rate = _rate(db, takes_reliefs=takes, bands=bands)
    with pytest.raises(pay.Refused, match="made_up needs"):
        pay.apply_rate(db, rate, _LINES)


def test_a_written_off_loan_owes_nothing_and_not_by_the_borrower(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _rate(db, takes_reliefs=False).tenant_id
    borrower, maker, other = uuid4(), uuid4(), uuid4()
    loan = pay.make_loan(
        db,
        tenant_id=tenant,
        actor=maker,
        employee_ref=str(borrower),
        purpose="made up",
        currency=SimpleNamespace(code="XTS", minor_units=2),
        principal=Decimal(100),
        interest="none",
        yearly_percent=Decimal(0),
        months=1,
        first_day=_FIRST,
    )
    pay.approve_loan(db, tenant_id=tenant, actor=other, loan_id=loan.id)
    pay.pay_out_loan(
        db,
        tenant_id=tenant,
        actor=other,
        loan_id=loan.id,
        on=_FIRST,
        reference="made-up",
    )
    words = {"tenant_id": tenant, "loan_id": loan.id, "reason": "made up"}
    with monkeypatch.context() as patched:
        patched.setattr(pay, "resolve", lambda *args, **kwargs: True)
        with pytest.raises(pay.Refused):
            pay.write_off_loan(db, actor=borrower, **words)
    pay.write_off_loan(db, actor=other, **words)
    assert pay.owed(db, loan) == 0


def test_money_moves_only_with_its_entry(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _rate(db, takes_reliefs=False).tenant_id
    loan = pay.make_loan(
        db,
        tenant_id=tenant,
        actor=uuid4(),
        employee_ref=str(uuid4()),
        purpose="made up",
        currency=SimpleNamespace(code="XTS", minor_units=2),
        principal=Decimal(100),
        interest="none",
        yearly_percent=Decimal(0),
        months=1,
        first_day=_FIRST,
    )
    pay.approve_loan(db, tenant_id=tenant, actor=uuid4(), loan_id=loan.id)
    words = {
        "tenant_id": tenant,
        "actor": uuid4(),
        "loan_id": loan.id,
        "on": _FIRST,
        "reference": "made-up",
    }
    seen: list[dict] = []

    class _Keeps(_Booked):
        def book(self, db, **kwargs):
            seen.append(kwargs)
            return "made-up"

    def _none():
        raise LedgerRefusal("No ledger is installed.")

    monkeypatch.setattr(books, "bound_ledger", _none)
    with pytest.raises(LedgerRefusal), db.begin_nested():
        pay.pay_out_loan(db, **words)
    monkeypatch.setattr(books, "bound_ledger", _Keeps)
    db.refresh(loan)
    pay.pay_out_loan(db, **words)
    lines = seen[0]["entry"].lines
    assert [(x.role, x.debit, x.credit) for x in lines] == [
        (books.STAFF_LOANS, Decimal(100), 0),
        (books.PAID_FROM, 0, Decimal(100)),
    ]


def test_pay_taken_back_comes_off_the_base_of_the_tax(db: Session) -> None:
    rate = _rate(db, takes_reliefs=False)
    whole = pay.apply_rate(db, rate, _LINES)
    assert pay.apply_rate(db, rate, _LINES, less=Decimal(400)) == whole * Decimal("0.6")


def test_the_payslip_names_the_account_the_loan_line_was_booked_to(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = SimpleNamespace(
        component_kind="deduction",
        evidence_ref="loans:made-up",
        amount=Decimal(50),
        liability_account_ref="1190",
    )
    monkeypatch.setattr(books, "_lines_of", lambda db, slip: [line])
    found = books.withheld_on(db, SimpleNamespace(), Decimal(50))
    assert (found.role, found.keys, found.debit) == (
        books.BY_CODE,
        (("code", "1190"),),
        Decimal(50),
    )
    monkeypatch.setattr(books, "_lines_of", lambda db, slip: [])
    with pytest.raises(LedgerRefusal):
        books.withheld_on(db, SimpleNamespace(), Decimal(50))
