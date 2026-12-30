"""A person asks for a loan: within the company's numbers, one at a time."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import loan_form
from dotmac_payroll.records import Loan
from dotmac_payroll.settings import OWN_LOAN_MOST


def _ctx(loans: list) -> SimpleNamespace:
    db = SimpleNamespace(
        get=lambda *a, **k: None,
        scalars=lambda query: SimpleNamespace(all=lambda: loans),
    )
    return SimpleNamespace(
        db=db, tenant_id=uuid4(), actor_id=str(uuid4()), now=datetime.now(UTC)
    )


@pytest.fixture
def company(monkeypatch) -> None:
    held = {"own_loan_most": 1000, "own_loan_months": 6, "own_loan_percent": 0}
    monkeypatch.setattr(loan_form, "resolve", lambda db, spec, **k: held[spec.key])
    monkeypatch.setattr(loan_form, "sends", lambda ctx: True)
    monkeypatch.setattr(loan_form, "company_currency", lambda *a: "NGN")
    monkeypatch.setattr(loan_form, "company_day", lambda *a: date(2026, 12, 20))
    monkeypatch.setattr(loan_form.pay, "owed", lambda db, loan: loan.principal)
    monkeypatch.setattr(
        loan_form.pay,
        "takes_loans",
        stand_in(loan_form.pay.takes_loans, lambda *a: True),
    )
    monkeypatch.setattr(
        loan_form.pay,
        "last_day_set",
        stand_in(loan_form.pay.last_day_set, lambda *a: False),
    )


def test_nobody_asks_until_the_company_sets_an_amount() -> None:
    assert OWN_LOAN_MOST.default == 0


@pytest.mark.parametrize(
    ("held", "amount", "months", "said"),
    [
        ([("paid_out", 800)], 300, 3, "may be owed"),
        ([("draft", 1)], 10, 3, "waits"),
        ([], 10, 7, "instalments"),
    ],
)
def test_what_is_refused(company, held, amount, months, said) -> None:
    loans = [
        SimpleNamespace(status=status, principal=Decimal(sum_)) for status, sum_ in held
    ]
    with pytest.raises(ConflictError, match=said):
        loan_form.from_own(
            _ctx(loans), uuid4(), {"principal": amount, "months": months}
        )


def test_the_first_instalment_is_next_months(company, monkeypatch) -> None:
    made: dict = {}
    monkeypatch.setattr(
        loan_form.pay,
        "make_loan",
        stand_in(
            loan_form.pay.make_loan,
            lambda db, **k: made.update(k) or SimpleNamespace(id=k["loan_id"]),
        ),
    )
    record = uuid4()
    ctx = _ctx([])
    assert loan_form.from_own(ctx, record, {"principal": 10, "months": 2}) == record
    assert made["first_day"] == date(2027, 1, 1)
    assert made["interest"] == "none" and made["employee_ref"] == ctx.actor_id


@pytest.mark.parametrize(
    ("takes", "last_day", "said"),
    [(False, None, "no loan instalments"), (True, date(2027, 3, 1), "last day")],
)
def test_nobody_borrows_what_no_payslip_takes_back(
    company, monkeypatch, takes, last_day, said
) -> None:
    monkeypatch.setattr(
        loan_form.pay,
        "takes_loans",
        stand_in(loan_form.pay.takes_loans, lambda *a: takes),
    )
    monkeypatch.setattr(
        loan_form.pay,
        "last_day_set",
        stand_in(loan_form.pay.last_day_set, lambda *a: bool(last_day)),
    )
    with pytest.raises(ConflictError, match=said):
        loan_form.from_own(_ctx([]), uuid4(), {"principal": 10, "months": 2})


def test_a_loan_knows_whose_it_is() -> None:
    assert "borrower_party_id" in Loan.__table__.c
