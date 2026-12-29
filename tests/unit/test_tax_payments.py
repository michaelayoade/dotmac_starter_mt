"""Paying the tax office: what is open, what is booked, and who may."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_tax import books, payments
from dotmac_tax.manifest import module

_DAY = datetime(2026, 1, 1, tzinfo=UTC)


def _filed(amount: str, later: int = 0, status: str = "filed") -> SimpleNamespace:
    return SimpleNamespace(
        status=status,
        payable_amount=Decimal(amount),
        filed_at=_DAY + timedelta(days=later),
    )


def _paid(amount: str, status: str = "recorded") -> SimpleNamespace:
    return SimpleNamespace(status=status, tax_amount=Decimal(amount))


def test_open_is_the_latest_filed_version_less_standing_payments() -> None:
    returns = [_filed("100", status="superseded"), _filed("80"), _filed("90", 1)]
    paid = [_paid("30"), _paid("50", "reversed")]
    assert payments.open_amount(returns, paid) == Decimal("60")


def test_nothing_is_open_before_filing() -> None:
    assert payments.open_amount([_filed("100", status="draft")], []) == 0


def test_tax_penalty_and_interest_are_debited_and_the_bank_credited() -> None:
    bank = uuid4()
    value = payments.Payment(
        return_id=uuid4(),
        obligation_id=uuid4(),
        bank_account_id=uuid4(),
        cash_account_id=bank,
        layout_code="vat",
        currency_code="USD",
        paid_on=date(2026, 2, 1),
        tax=Decimal("10"),
        penalty=Decimal("2"),
        interest=Decimal("1"),
        reference="made-up",
    )
    lines = payments.payment_entry(None, value, None).lines
    assert [(x.role, x.debit, x.credit) for x in lines] == [
        (books.TAX_OWED, 10, 0),
        (books.PENALTY, 2, 0),
        (books.INTEREST, 1, 0),
        ("", 0, 13),
    ]
    assert lines[0].keys == ((books.RETURN_KEY, "vat"),)
    assert lines[-1].account_id == bank


def test_paying_and_taking_back_have_rights_of_their_own() -> None:
    assert payments.RECORD.permission != payments.REVERSE.permission
    assert payments.RECORD.person_only and payments.REVERSE.person_only
    codes = {p.code for p in module.permissions}
    assert payments.RECORD.permission in codes
    assert payments.REVERSE.permission in codes


def test_payments_are_written_by_their_commands_only() -> None:
    status = {t.table: t.status for t in module.money_tables}
    assert status["tax_payments"] == "road"


@pytest.mark.parametrize(("held", "asked"), [(None, 1), ("matched", 0)])
def test_a_withdrawal_that_did_not_happen_is_asked_again(
    monkeypatch, held, asked
) -> None:
    undone = SimpleNamespace(id=uuid4())
    answers = iter(([], [undone]))
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(all=lambda: next(answers)))
    withdrawn: list[object] = []
    keeper = SimpleNamespace(
        standing=lambda *a: True,
        held=lambda *a: held,
        back=lambda ctx, ref, why: withdrawn.append(ref),
    )
    monkeypatch.setattr(payments, "bank", lambda: keeper)
    payments.note_again(db, uuid4(), datetime(2026, 8, 20, tzinfo=UTC))
    assert len(withdrawn) == asked


def test_a_payment_is_not_recorded_without_a_bank_account() -> None:
    """D-1959."""
    asked = next(
        field
        for item in module.lists
        for action in item.actions
        if action.code == "record_payment"
        for field in action.fields
        if field.name == "bank_account"
    )

    assert asked.required
