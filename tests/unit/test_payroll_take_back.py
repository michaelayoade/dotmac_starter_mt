"""Pay found too high by a later change of days: proposed, approved, told, then
taken within the share. Written from the rules; not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import differences, pay
from dotmac_payroll.models import PayrollCalculation, PayrollLiability
from dotmac_payroll.ports import DAYS_SOURCES
from dotmac_payroll.records import Loan, PayTakeBack
from dotmac_payroll.settings import TAKE_BACK
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_differences as plus
from tests.unit import test_payroll_final_pay as road

chosen, db, days = road.chosen, road.db, plus.days
_as_an_action = road._as_an_action
_JUNE = (date(2030, 6, 1), date(2030, 6, 30))


@pytest.fixture
def on(chosen: dict[str, object]) -> None:
    chosen[TAKE_BACK.key] = True


@pytest.fixture
def heard(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Keys of the messages that were handed over."""
    keys: set[str] = set()
    monkeypatch.setattr(
        pay,
        "active_contributions",
        lambda point: (object(),) if point == DAYS_SOURCES else (),
    )
    monkeypatch.setattr(pay, "company_day", lambda *a: date(2030, 7, 1))
    monkeypatch.setattr(
        pay, "raise_notice", stand_in(pay.raise_notice, lambda *a, **k: 1)
    )
    monkeypatch.setattr(
        pay,
        "notice_accepted_at",
        lambda db, tenant, code, key: datetime.now(UTC) if key in keys else None,
    )
    return keys


def _june_too_high(db: Session, days: plus._Days):
    """June paid at half and really paid; then only a quarter was due."""
    tenant, person = road._paid_person(db)
    made = plus._month(db, tenant, person, 6, "june")
    plus._posted(db, made)
    # What posting would write: June's net, owed to the person.
    (calculation,) = db.scalars(select(PayrollCalculation))
    db.add(
        PayrollLiability(
            tenant_id=tenant.id,
            run_id=made.run_id,
            calculation_id=calculation.id,
            liability_key="employee-net-pay",
            beneficiary_type="employee",
            beneficiary_ref=person,
            component_id=None,
            liability_account_ref="made-up",
            amount=calculation.net_amount,
            amount_settled=Decimal(0),
            currency_code="XTS",
            minor_units=2,
            status="outstanding",
        )
    )
    db.flush()
    days.june = Decimal("0.25")
    days.named = (("leave", uuid4(), "unpaid leave approved"),)
    return tenant, person


def _paid(monkeypatch: pytest.MonkeyPatch, amount: int) -> None:
    """What really left on June's net, without the payment road."""
    monkeypatch.setattr(
        pay, "paid_amount", stand_in(pay.paid_amount, lambda *a: Decimal(amount))
    )


def _draft(db: Session, tenant) -> int:
    return pay.draft_take_backs(db, tenant_id=tenant.id, actor=uuid4())


def test_switched_off_nothing_is_proposed(
    db: Session, days: plus._Days, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _ = _june_too_high(db, days)
    _paid(monkeypatch, 500)
    assert _draft(db, tenant) == 0
    assert not db.scalars(select(Loan)).all()


def test_one_draft_for_the_net_and_never_a_second(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = _june_too_high(db, days)
    _paid(monkeypatch, 500)
    assert _draft(db, tenant) == 1
    assert _draft(db, tenant) == 0
    (loan,) = db.scalars(select(Loan))
    assert (loan.status, loan.principal, loan.over_gross) == ("draft", 250, 0)
    (row,) = db.scalars(select(PayTakeBack))
    assert (row.part_paid, row.part_due) == (Decimal("0.5"), Decimal("0.25"))


def test_a_dropped_one_is_not_proposed_again(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = _june_too_high(db, days)
    _paid(monkeypatch, 500)
    _draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.drop_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    assert _draft(db, tenant) == 0


def test_nothing_of_a_payslip_that_was_not_paid(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = _june_too_high(db, days)
    _paid(monkeypatch, 100)
    assert _draft(db, tenant) == 0


def test_not_in_a_pay_before_the_person_was_told_then_within_the_share(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, person = _june_too_high(db, days)
    _paid(monkeypatch, 500)
    _draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    assert not pay.told(db, loan)
    july = plus._month(db, tenant, person, 7, "july")
    assert road._lines(db, july.run_id).get("loans", 0) == 0
    pay.cancel_run(
        db, tenant_id=tenant.id, actor=uuid4(), run_id=july.run_id, reason="x"
    )
    heard.add(f"{pay.TAKE_BACK_NOTICE.code}:{loan.id}")
    august = plus._month(db, tenant, person, 8, "august")
    # 250 over three instalments, far under a third of 1000.
    assert road._lines(db, august.run_id)["loans"] == Decimal("83.33")


def test_days_given_back_after_a_take_back_are_due_again(
    db: Session,
    days: plus._Days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, person = _june_too_high(db, days)
    _paid(monkeypatch, 500)
    _draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    days.june = Decimal("0.4")
    found = differences.outstanding(db, tenant.id, person, *_JUNE, days.source())
    assert isinstance(found, differences.Due)
    assert [line[3] for line in found.lines.values()] == [150]
