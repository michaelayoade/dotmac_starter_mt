"""What is booked is written outside the command, a bank confirmation makes one
payment, and what a person typed stays on payroll. Made-up data."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking.paying import PaidByBankV1
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import moves_value
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import (
    actions,
    bank,
    books,
    loan_commands,
    pay,
    payment_actions,
    settlement_books,
)
from dotmac_payroll.manifest import module
from dotmac_payroll.records import Loan, LoanRepayment, PayrollRun, Payslip


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(books, "company_day", lambda db, tenant, at: at.date())


class _Ledger:
    def __init__(self) -> None:
        self.said: list[dict] = []

    def book(self, db, **kwargs):
        self.said.append(kwargs)

    def reverse(self, db, **kwargs):
        self.said.append(kwargs)


@pytest.fixture
def ledger(monkeypatch: pytest.MonkeyPatch) -> _Ledger:
    found = _Ledger()
    monkeypatch.setattr(books, "bound_ledger", lambda: found)
    return found


@pytest.mark.parametrize(
    "model,code",
    [
        (PayrollRun, "post"),
        (Payslip, "reverse"),
        (Loan, "approve"),
        (Loan, "pay_out"),
        (Loan, "write_off"),
    ],
)
def test_what_books_is_carried_by_payroll(model, code) -> None:
    assert moves_value(model, code)


def test_an_undoing_is_kept_back_and_says_fixed_words(ledger: _Ledger) -> None:
    loan = SimpleNamespace(tenant_id=uuid4())
    with books.kept_back() as entries:
        books.take_back_repayment(None, loan, uuid4(), actor=uuid4())
    assert ledger.said == []
    for write in entries:
        write()
    assert [line["reason"] for line in ledger.said] == [books.TAKEN_BACK]


def test_one_bank_confirmation_is_one_payment() -> None:
    account = uuid4()
    done = [
        PaidByBankV1(
            source_id=uuid4(),
            day=date(2030, 1, 31),
            reference="made-up",
            bank_account_id=account,
            cash_account_ref=str(uuid4()),
            key=Key("form", f"press:{number}"),
        )
        for number in (1, 2)
    ]
    (paid,) = bank._paid_together(None, done)
    command, first = paid.command, paid.value
    (repeat,) = bank._paid_together(None, done)
    again = repeat.value
    assert paid.then is not None
    assert first == again  # the same confirmation, the same payment
    assert command.name == "payroll.payment.record"
    assert command.permission == "payroll.run.pay"
    assert first.parts == tuple(line.source_id for line in done)
    assert (first.bank_account_id, first.day, first.reference, first.note_bank) == (
        account,
        date(2030, 1, 31),
        "made-up",
        False,
    )


def test_an_amount_fills_the_oldest_months_first(monkeypatch) -> None:
    older, newer = uuid4(), uuid4()
    months = [
        (older, date(2030, 1, 1), date(2030, 1, 31), Decimal(100)),
        (newer, date(2030, 2, 1), date(2030, 2, 28), Decimal(100)),
    ]
    monkeypatch.setattr(
        payment_actions, "_due", lambda ctx: {"x": ("2100", "fund", "XTS", months)}
    )
    made: list[tuple] = []
    monkeypatch.setattr(
        settlement_books,
        "record_statutory",
        stand_in(settlement_books.record_statutory, lambda *a: made.append(a)),
    )
    ctx = SimpleNamespace(db=SimpleNamespace(get=lambda *a: None), tenant_id=uuid4())
    asked = {
        "owed": "x",
        "paying": "130",
        "paid_from": str(uuid4()),
        "paid_day": "2030-03-01",
        "bank_reference": "made-up",
    }
    payment_actions.make(ctx, uuid4(), asked)
    assert made[0][7] == [(older, Decimal(100)), (newer, Decimal(30))]
    with pytest.raises(ConflictError):
        payment_actions.make(ctx, uuid4(), {**asked, "paying": "201"})


@pytest.mark.parametrize("code", ["payroll.statutory.pay", "payroll.payment.take_back"])
def test_the_new_rights_are_held_by_nobody(code: str) -> None:
    (spec,) = (p for p in module.permissions if p.code == code)
    assert spec.sensitive
    assert tuple(spec.default_roles) == (code,)


def test_a_loan_keeps_when_it_was_made() -> None:
    column = Loan.__table__.c.created_at
    assert column.nullable and column.server_default is not None


def _file_line(cash: str) -> PaidByBankV1:
    return PaidByBankV1(
        source_id=uuid4(),
        day=date(2030, 1, 31),
        reference="made-up",
        bank_account_id=uuid4(),
        cash_account_ref=cash,
        key=Key("form", "press"),
    )


@dataclass(frozen=True)
class _PayOut:
    booking: object = None


def _asked(monkeypatch, status: str) -> tuple[list, SimpleNamespace]:
    booked: list = []
    monkeypatch.setattr(
        pay,
        "_loan",
        lambda db, tenant, key: SimpleNamespace(
            id=key, status=status, principal=Decimal(100), currency_code="XTS"
        ),
    )
    entry = books.payout_entry
    monkeypatch.setattr(
        books,
        "payout_entry",
        stand_in(
            books.payout_entry, lambda loan, **w: booked.append(w) or entry(loan, **w)
        ),
    )
    monkeypatch.setattr(bank, "asked_command", lambda *a: _PayOut())
    ctx = SimpleNamespace(
        db=SimpleNamespace(info={}), tenant_id=uuid4(), actor_id=str(uuid4())
    )
    return booked, ctx


def test_a_loan_paid_by_file_is_booked_once_and_hands_banking_its_command(
    monkeypatch,
) -> None:
    booked, ctx = _asked(monkeypatch, "approved")
    cash = uuid4()
    done = _file_line(str(cash))
    ((command, value),) = bank._loan_paid(ctx, done)
    assert command.booking.kind == "loan_payout" and value.record_id == done.source_id
    assert command.booking.entry(None, None, None).lines[1].account_id == cash
    assert [line["from_account"] for line in booked] == [cash]
    assert done.source_id in ctx.db.info[pay.BOOKED_BY_BANK]


@pytest.mark.parametrize("status,cash", [("approved", ""), ("paid_out", None)])
def test_a_loan_paid_by_file_is_refused_with_nothing_booked(
    monkeypatch, status: str, cash: str | None
) -> None:
    booked, ctx = _asked(monkeypatch, status)
    with pytest.raises(pay.Refused):
        bank._loan_paid(ctx, _file_line(str(uuid4()) if cash is None else cash))
    assert booked == [] and ctx.db.info == {}


def test_the_bank_mark_skips_the_entry_once_only(monkeypatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(
        pay,
        "mark_loan_paid",
        stand_in(pay.mark_loan_paid, lambda db, **w: said.append("moved")),
    )
    monkeypatch.setattr(
        pay,
        "pay_out_loan",
        stand_in(pay.pay_out_loan, lambda db, **w: said.append("booked")),
    )
    loan = SimpleNamespace(id=uuid4())
    db = SimpleNamespace(info={pay.BOOKED_BY_BANK: {loan.id}})
    value = SimpleNamespace(values={"paid_on": date(2030, 1, 1), "reference": "x"})
    for _ in range(2):
        actions._pay_out(db, loan, value, tenant_id=uuid4(), actor=uuid4(), now=None)
    assert said == ["moved", "booked"]


def test_what_books_takes_the_books_after_its_status() -> None:
    for model, code in (
        (PayrollRun, "post"),
        (Payslip, "reverse"),
        (Loan, "approve"),
        (Loan, "pay_out"),
        (Loan, "write_off"),
    ):
        steps = {
            PayrollRun: actions.RUN_STEPS,
            Payslip: actions.SLIP_STEPS,
            Loan: actions.LOAN_STEPS,
        }[model]
        assert steps[code].then, code


def test_every_table_a_step_writes_has_its_place() -> None:
    for steps in (actions.RUN_STEPS, actions.SLIP_STEPS, actions.LOAN_STEPS):
        for step in steps.values():
            assert {m.__tablename__ for m in step.writes} <= set(module.lock_order)


def test_a_repayment_by_hand_is_a_command_of_its_own() -> None:
    assert loan_commands.REPAY.permission == "payroll.loan.pay"
    assert loan_commands.REPAY.then
    assert loan_commands.REPAY.writes == (LoanRepayment,)
