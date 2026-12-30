"""The must-be-right points of a salary run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.commands import Locked
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import books, loan_commands, month, pay
from dotmac_payroll.models import PayrollLiability, PayrollRun
from dotmac_payroll.records import (
    Loan,
    PayAccount,
    PayRate,
    Payslip,
)
from dotmac_payroll.settings import SECOND_ACCOUNT, SECOND_PERSON
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests import payroll_road
from tests.unit.test_payroll_service import paid_from


@pytest.fixture(autouse=True)
def _as_an_action() -> Iterator[None]:
    """A status changes by its actions only. These tests are of the functions
    the actions run, so the command road is stood in for."""
    tables = [PayrollRun.__table__, Loan.__table__, Payslip.__table__]
    with _steps_by_action(tables, tables):
        yield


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
            if table.schema == "mod_payroll" or table.name in ("tenants", "parties")
        ],
    )
    monkeypatch.setattr(
        pay, "_record", stand_in(pay._record, lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(
        pay, "resolve", lambda db, spec, **kwargs: spec.default, raising=True
    )
    monkeypatch.setattr(books, "bound_ledger", _Booked)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _tenant(db: Session) -> Tenant:
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    return tenant


def _loan(db: Session, tenant: Tenant, actor, **terms) -> Loan:
    values = {
        "employee_ref": str(uuid4()),
        "purpose": "made up",
        "currency": SimpleNamespace(code="XTS", minor_units=2),
        "principal": Decimal(1200),
        "interest": "reducing",
        "yearly_percent": Decimal(12),
        "months": 12,
        "first_day": date(2030, 1, 1),
        **terms,
    }
    return pay.make_loan(db, tenant_id=tenant.id, actor=actor, **values)


def _repay(db: Session, tenant: Tenant, actor, loan: Loan, principal, interest):
    """What `payroll.loan.repay` runs on its locked loan. The road itself (the
    right, the lock, once per press, the books after) is the kernel's."""
    value = loan_commands.Repaid(uuid4(), loan.id, principal, interest, "made-up")
    loan_commands.REPAY.rule(
        Locked({Loan: [loan]}, str(actor), tenant.id), value, datetime.now(UTC)
    )


def _second_person_on(monkeypatch: pytest.MonkeyPatch) -> None:
    usual = pay.resolve
    asked = (SECOND_PERSON, SECOND_ACCOUNT)
    monkeypatch.setattr(
        pay,
        "resolve",
        lambda db, spec, **k: True if spec in asked else usual(db, spec, **k),
    )


def test_one_person_approves_their_own_loan_and_the_history_says_so(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SECOND_PERSON.default is False and SECOND_ACCOUNT.default is False
    tenant, borrower = _tenant(db), uuid4()
    loan = _loan(db, tenant, borrower, employee_ref=str(borrower))
    said: list[str] = []
    monkeypatch.setattr(
        pay,
        "_record",
        stand_in(pay._record, lambda db, t, a, action, *rest: said.append(action)),
    )

    pay.approve_loan(db, tenant_id=tenant.id, actor=borrower, loan_id=loan.id)

    assert said == [pay.AUDIT_OWN_LOAN]


def test_a_loan_goes_down_only_by_money_received(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _second_person_on(monkeypatch)
    tenant, maker, other = _tenant(db), uuid4(), uuid4()
    loan = _loan(db, tenant, maker)
    with pytest.raises(pay.Refused):
        pay.approve_loan(db, tenant_id=tenant.id, actor=maker, loan_id=loan.id)
    pay.approve_loan(db, tenant_id=tenant.id, actor=other, loan_id=loan.id)
    pay.pay_out_loan(
        db,
        tenant_id=tenant.id,
        actor=other,
        loan_id=loan.id,
        on=date(2030, 1, 1),
        reference="made-up",
    )
    assert pay.instalment(db, loan, 2) == (Decimal("100.00"), Decimal("12.00"))
    assert pay.owed(db, loan) == 1200
    _repay(db, tenant, other, loan, Decimal(100), Decimal(12))
    # interest on what is left, on principal only
    assert pay.instalment(db, loan, 2) == (Decimal("100.00"), Decimal("11.00"))
    with pytest.raises(pay.Refused):
        _repay(db, tenant, other, loan, Decimal(1101), Decimal(0))


def test_with_a_second_person_nobody_approves_the_loan_that_pays_them(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _second_person_on(monkeypatch)
    tenant, borrower = _tenant(db), uuid4()
    loan = _loan(db, tenant, uuid4(), employee_ref=str(borrower))
    with pytest.raises(pay.Refused):
        pay.approve_loan(db, tenant_id=tenant.id, actor=borrower, loan_id=loan.id)


def test_a_percent_rate_takes_only_what_it_names(db: Session) -> None:
    rate = PayRate(
        code="made_up",
        method="percent",
        percent=Decimal(10),
        base_codes="basic",
        periods_a_year=12,
    )
    lines = (("basic", "earning", Decimal(1000)), ("fuel", "earning", Decimal(500)))
    assert pay.apply_rate(db, rate, lines) == 100
    with pytest.raises(pay.Refused):
        pay.apply_rate(db, rate, lines[1:])


def test_one_part_of_a_salary_comes_back_and_the_others_stand(db: Session) -> None:
    tenant, actor = _tenant(db), uuid4()
    net = PayrollLiability(
        tenant_id=tenant.id,
        run_id=uuid4(),
        calculation_id=uuid4(),
        liability_key="employee-net-pay",
        beneficiary_type="employee",
        beneficiary_ref=str(uuid4()),
        liability_account_ref="made-up",
        amount=Decimal(100),
        amount_settled=Decimal(0),
        currency_code="XTS",
        minor_units=2,
        status="outstanding",
    )
    db.add(net)
    db.flush()
    now = datetime.now(UTC)
    first, second = (
        payroll_road.record_liability_settlement(
            db,
            tenant_id=tenant.id,
            payment_id=paid_from(db, tenant.id),
            liability_id=net.id,
            amount=Money(Decimal(value), Currency("XTS", 2)),
            settlement_ref=f"made-up-{value}",
            evidence_ref="made-up",
            recorded_by_id=actor,
            recorded_at=now,
        )
        for value in (40, 60)
    )
    payroll_road.reverse_liability_settlement(
        db,
        tenant_id=tenant.id,
        settlement_id=first.id,
        return_ref="back",
        reason="made up",
        reversed_by_id=actor,
        reversed_at=datetime.now(UTC),
        one_part=True,
    )
    assert net.amount_settled == second.amount == 60


def test_a_changed_account_is_approved_again_by_somebody_else(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _second_person_on(monkeypatch)
    tenant = _tenant(db)
    owner, other = uuid4(), uuid4()
    row = PayAccount(
        tenant_id=tenant.id,
        employee_ref=str(owner),
        account_name="Test Person",
        bank_code="001",
        number_secret_sealed="sealed-stand-in",
    )
    db.add(row)
    db.flush()
    assert row.number_approved_at is None
    with pytest.raises(pay.Refused):
        pay.approve_account(db, tenant_id=tenant.id, actor=owner, account_id=row.id)
    pay.approve_account(db, tenant_id=tenant.id, actor=other, account_id=row.id)
    assert row.number_approved_by == other

    row.bank_code = "002"
    db.flush()
    assert row.number_approved_at is None


def test_without_a_second_person_the_holder_approves_their_own_change(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    owner = uuid4()
    row = PayAccount(
        tenant_id=tenant.id,
        employee_ref=str(owner),
        account_name="Test Person",
        bank_code="001",
        number_secret_sealed="sealed-stand-in",
    )
    db.add(row)
    db.flush()
    said: list[str] = []
    monkeypatch.setattr(
        pay,
        "_record",
        stand_in(pay._record, lambda db, t, a, action, *rest: said.append(action)),
    )
    monkeypatch.setattr(pay, "resolve", lambda *args, **kwargs: False)

    pay.approve_account(db, tenant_id=tenant.id, actor=owner, account_id=row.id)

    assert said == [pay.AUDIT_OWN_ACCOUNT]


def test_an_owner_approved_account_is_on_the_month_list_by_name_only_for_readers(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    owner = uuid4()
    row = PayAccount(
        tenant_id=tenant.id,
        employee_ref=str(owner),
        account_name="Test Person",
        bank_code="001",
        number_secret_sealed="sealed-stand-in",
    )
    db.add(row)
    db.flush()
    monkeypatch.setattr(pay, "resolve", lambda *args, **kwargs: False)
    pay.approve_account(db, tenant_id=tenant.id, actor=owner, account_id=row.id)

    today = datetime.now(UTC).date()
    found = month.own_accounts(db, tenant.id, today, today)
    assert [one.id for one in found] == [row.id]
    assert month.account_lines(found) == [
        "1 pay account approved by the owner themselves"
    ]
    assert month._OwnAccountNames.right == month.ACCOUNT_READ
    assert month._OwnAccountNames.kept_at_close is False


def test_an_account_changed_and_approved_by_one_person_is_on_the_list(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, owner, clerk = _tenant(db), uuid4(), uuid4()
    row = PayAccount(
        tenant_id=tenant.id,
        employee_ref=str(owner),
        account_name="Test Person",
        bank_code="001",
        number_secret_sealed="sealed-stand-in",
    )
    db.add(row)
    db.flush()
    row.number_changed_by = clerk
    monkeypatch.setattr(pay, "resolve", lambda *args, **kwargs: False)
    pay.approve_account(db, tenant_id=tenant.id, actor=clerk, account_id=row.id)

    today = datetime.now(UTC).date()
    assert month.own_accounts(db, tenant.id, today, today) == []
    found = month.others_accounts(db, tenant.id, today, today)
    assert [one.id for one in found] == [row.id]
