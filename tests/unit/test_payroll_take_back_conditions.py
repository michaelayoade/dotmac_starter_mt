"""A cut take-back is noted as what is really taken, and the same money is not
claimed a second time by hand. Written from the rules; not run."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.waiting import MINE, MyTeam
from dotmac_payroll import differences, office, pay
from dotmac_payroll.records import Loan, Payslip, PayTakeBack
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_take_back as base

chosen, db, days = base.chosen, base.db, base.days
on, heard, _as_an_action = base.on, base.heard, base._as_an_action


def test_a_cut_amount_is_noted_as_what_is_taken(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, person = base._june_too_high(db, days)
    # 250 too much, but only 200 of the payslip is left to claim against.
    _already_asked(monkeypatch, 300)
    base._paid(monkeypatch, 500)
    assert base._draft(db, tenant) == 1
    loan = db.scalar(select(Loan))
    (row,) = db.scalars(select(PayTakeBack))
    assert loan.principal == 200
    assert sum(Decimal(line[4]) for line in row.lines) == 200
    assert "200.00 of 250.00" in loan.purpose
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    days.june = Decimal("0.5")
    found = differences.outstanding(db, tenant.id, person, *base._JUNE, days.source())
    # given back: what was taken, not the whole difference
    assert isinstance(found, differences.Due)
    assert [line[3] for line in found.lines.values()] == [200]


def _already_asked(monkeypatch: pytest.MonkeyPatch, amount: int) -> None:
    monkeypatch.setattr(
        pay, "claimed_back", stand_in(pay.claimed_back, lambda *a: Decimal(amount))
    )


def test_a_dropped_cut_one_is_not_drafted_again(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = base._june_too_high(db, days)
    _already_asked(monkeypatch, 300)
    base._paid(monkeypatch, 500)
    base._draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.drop_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    assert base._draft(db, tenant) == 0


def test_no_claim_by_hand_beside_a_take_back_without_saying_it_is_other_pay(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = base._june_too_high(db, days)
    base._paid(monkeypatch, 500)
    base._draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    slip = db.scalar(select(Payslip))
    assert "250.00 is being taken back" in pay.take_back_said(db, tenant.id, slip)
    ask = {
        "tenant_id": tenant.id,
        "actor": uuid4(),
        "payslip_id": slip.id,
        "amount": Decimal(100),
        "months": 1,
        "first_day": date(2030, 7, 1),
        "reason": "made up",
        "gross": Decimal(0),
    }
    with pytest.raises(pay.Refused, match="taken once"):
        pay.claim_overpaid(db, **ask)
    monkeypatch.setattr(pay, "takes_loans", stand_in(pay.takes_loans, lambda *a: True))
    assert pay.claim_overpaid(db, **ask, other_pay=True).principal == 100


def test_the_office_is_asked_until_somebody_says_it_is_done(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = base._june_too_high(db, days)
    base._paid(monkeypatch, 500)
    base._draft(db, tenant)
    loan = db.scalar(select(Loan))
    ctx = SimpleNamespace(db=db, tenant_id=tenant.id)
    (row,) = db.scalars(select(PayTakeBack))
    row.lines = [*row.lines, [str(uuid4()), "tax", "Tax", "deduction", "25.00"]]

    def ask() -> list:
        return list(office._figures(ctx, MINE, lambda right: True, MyTeam()))

    # a draft asks nothing yet
    assert not ask()
    say = {"tenant_id": tenant.id, "actor": uuid4(), "loan_id": loan.id}
    with pytest.raises(pay.Refused, match="approved take-back"):
        pay.figures_set_right(db, **say, words="made up")
    loan.status = "paid_out"
    db.flush()
    (line,) = ask()
    assert "June 2030" in line.title and "Tax XTS 25.00" in line.title
    pay.figures_set_right(db, **say, words="made up")
    assert not ask()
    with pytest.raises(pay.Refused, match="said already"):
        pay.figures_set_right(db, **say, words="again")


def _approved_take_back(db: Session, days, monkeypatch: pytest.MonkeyPatch):
    tenant, person = base._june_too_high(db, days)
    base._paid(monkeypatch, 500)
    base._draft(db, tenant)
    loan = db.scalar(select(Loan))
    pay.approve_loan(db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id)
    return tenant, person, loan


def test_what_was_written_off_is_not_given_back(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, person, loan = _approved_take_back(db, days, monkeypatch)
    pay.write_off_loan(
        db, tenant_id=tenant.id, actor=uuid4(), loan_id=loan.id, reason="made up"
    )
    month = (db, tenant.id, person, *base._JUNE, days.source())
    # the days still short: forgiven, and not asked a second time
    assert differences.outstanding(*month) is None
    days.june = Decimal(1)
    assert differences.outstanding(*month) is None


def test_given_back_after_a_part_was_written_off(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, person, loan = _approved_take_back(db, days, monkeypatch)
    loan.written_off = Decimal(100)  # 150 of 250 really taken
    db.flush()
    days.june = Decimal(1)
    found = differences.outstanding(db, tenant.id, person, *base._JUNE, days.source())
    assert isinstance(found, differences.Due)
    assert [line[3] for line in found.lines.values()] == [150]


def test_a_correction_is_asked_back_when_the_take_back_is_withdrawn(
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _, loan = _approved_take_back(db, days, monkeypatch)
    (row,) = db.scalars(select(PayTakeBack))
    row.lines = [*row.lines, [str(uuid4()), "tax", "Tax", "deduction", "25.00"]]
    db.flush()
    ctx = SimpleNamespace(db=db, tenant_id=tenant.id)

    def ask() -> list:
        return list(office._turn_back(ctx, MINE, lambda right: True, MyTeam()))

    say = {"tenant_id": tenant.id, "actor": uuid4(), "loan_id": loan.id}
    pay.figures_set_right(db, **say, words="made up")
    assert not ask()
    pay.withdraw_loan_approval(**{**say, "actor": uuid4()}, db=db)
    (line,) = ask()
    assert "June 2030" in line.title and "Tax XTS 25.00" in line.title
    pay.figures_set_right(db, **say, words="turned back")
    assert not ask()
    with pytest.raises(pay.Refused, match="said already"):
        pay.figures_set_right(db, **say, words="again")
