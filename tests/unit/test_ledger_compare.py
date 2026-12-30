"""D-612: the ledger against what the bank says (written from the rule, not run).

should = statement closing - on the bank only + noted here only
"""

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import ledger_compare
from dotmac_kernel.booking import LedgerBalance
from dotmac_kernel.testing.stand_ins import stand_in

DAY = date(2026, 3, 31)


def _account(name="Main", status="active", private=False):
    return SimpleNamespace(
        id=uuid4(), account_name=name, status=status, is_private=private
    )


def _patch(monkeypatch, closings, unmatched, balance):
    monkeypatch.setattr(ledger_compare, "_closings", lambda db, t, a: closings[a])
    monkeypatch.setattr(
        ledger_compare, "_unmatched", lambda db, t, a, day: unmatched[a]
    )
    monkeypatch.setattr(
        ledger_compare,
        "ledger_balance",
        stand_in(ledger_compare.ledger_balance, lambda *a: balance),
    )


def test_a_line_not_placed_and_money_never_booked_are_both_said(monkeypatch):
    one = _account()
    _patch(
        monkeypatch,
        {one.id: {DAY: Decimal(258500)}},
        {one.id: ([Decimal(60000)], [])},
        LedgerBalance(Decimal(100000), Decimal(0), Decimal(0), 0),
    )
    found = ledger_compare._group(None, uuid4(), "ref", "NGN", [one], DAY).found
    assert (found.said, found.difference) == (Decimal(198500), Decimal(-98500))
    assert found.unexplained == Decimal(-98500)


def test_causes_that_cancel_are_both_shown(monkeypatch):
    one = _account()
    _patch(
        monkeypatch,
        {one.id: {DAY: Decimal(1000)}},
        {one.id: ([Decimal(500), Decimal(-500)], [])},
        LedgerBalance(Decimal(1000), Decimal(0), Decimal(0), 0),
    )
    found = ledger_compare._group(None, uuid4(), "ref", "NGN", [one], DAY).found
    amounts = [amount for _, amount in found.causes]
    assert Decimal(500) in amounts and Decimal(-500) in amounts
    assert found.difference == 0


@pytest.mark.parametrize(
    ("not_booked", "later"), [(Decimal(700), Decimal(0)), (Decimal(0), Decimal(700))]
)
def test_a_booking_missing_or_posted_later_explains_the_difference(
    monkeypatch, not_booked, later
):
    one = _account()
    _patch(
        monkeypatch,
        {one.id: {DAY: Decimal(700)}},
        {one.id: ([], [])},
        LedgerBalance(Decimal(0), later, not_booked, 0),
    )
    found = ledger_compare._group(None, uuid4(), "ref", "NGN", [one], DAY).found
    assert (found.difference, found.unexplained) == (Decimal(-700), Decimal(0))


def test_two_accounts_of_one_ledger_account_need_one_closing_day(monkeypatch):
    first, second = _account("A"), _account("B")
    _patch(
        monkeypatch,
        {first.id: {DAY: Decimal(1)}, second.id: {date(2026, 3, 30): Decimal(1)}},
        {first.id: ([], []), second.id: ([], [])},
        LedgerBalance(Decimal(2), Decimal(0), Decimal(0), 0),
    )
    found = ledger_compare._group(
        None, uuid4(), "ref", "NGN", [first, second], DAY
    ).found
    assert found.problem and found.difference is None


def test_no_ledger_is_not_agreement(monkeypatch):
    one = _account()
    _patch(monkeypatch, {one.id: {DAY: Decimal(0)}}, {one.id: ([], [])}, None)
    found = ledger_compare._group(None, uuid4(), "ref", "NGN", [one], DAY).found
    assert found.problem and found.unexplained is None


def test_a_payment_naming_no_bank_is_listed_once_for_one_line(monkeypatch) -> None:
    """D-1082: two lines of 40,000 booked by a rule, one payment with no bank."""
    waiting = [("billing.payment:1", Decimal(40000))]
    monkeypatch.setattr(ledger_compare, "active_contributions", lambda point: (1,))
    monkeypatch.setattr(ledger_compare, "resolve_strict", lambda *a, **k: 3)
    monkeypatch.setattr(
        ledger_compare, "untied", stand_in(ledger_compare.untied, lambda *a: waiting)
    )
    db = SimpleNamespace(
        execute=lambda q: SimpleNamespace(
            all=lambda: [(Decimal(40000), DAY), (Decimal(40000), DAY)]
        )
    )
    found = ledger_compare._unnamed(
        db, uuid4(), uuid4(), "NGN", DAY.replace(day=1), DAY, set()
    )
    assert found == [Decimal(40000)]
