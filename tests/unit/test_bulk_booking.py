"""One press over ticked rows that books: what is shown, and what stays one by
one."""

import uuid
from decimal import Decimal

from dotmac_kernel.booking import BookedLine
from dotmac_kernel.list_action import (
    BOOKS_NOTHING,
    CASH_UNKNOWN,
    booked_seal,
    not_in_bulk,
    pays_out,
)
from dotmac_kernel.list_bulk import _accounts, _totals

BANK, PAYABLE = uuid.uuid4(), uuid.uuid4()


def _line(account: uuid.UUID, debit: str, credit: str, *, cash: bool) -> BookedLine:
    return BookedLine(
        account,
        "1000 Bank" if cash else "2000 Payable",
        "accounting.account.read",
        "XTS",
        Decimal(debit),
        Decimal(credit),
        cash=cash,
    )


def test_what_credits_cash_pays_money_out() -> None:
    assert pays_out([_line(BANK, "0", "5", cash=True)])
    assert not pays_out([_line(BANK, "5", "0", cash=True)])
    assert not pays_out([_line(PAYABLE, "0", "5", cash=False)])


def test_the_seal_is_over_accounts_and_amounts_not_their_order() -> None:
    one = _line(PAYABLE, "5.00", "0", cash=False)
    two = _line(BANK, "0", "5", cash=False)
    assert booked_seal([one, two]) == booked_seal([two, one])
    assert booked_seal([one]) != booked_seal([_line(PAYABLE, "6", "0", cash=False)])


def test_sums_per_currency_and_per_account() -> None:
    lines = [
        _line(PAYABLE, "5", "0", cash=False),
        _line(PAYABLE, "7", "0", cash=False),
        _line(BANK, "0", "12", cash=False),
    ]
    assert _totals(lines) == (("XTS", Decimal(12)),)
    assert [(a[0], a[3], a[4]) for a in _accounts(lines)] == [
        ("1000 Bank", Decimal(0), Decimal(12)),
        ("2000 Payable", Decimal(12), Decimal(0)),
    ]


def test_nothing_booked_or_cash_unknown_is_done_one_by_one() -> None:
    assert not_in_bulk([]) is BOOKS_NOTHING
    unknown = BookedLine(BANK, "bank", "", "XTS", Decimal(5), Decimal(0))
    assert not_in_bulk([unknown]) is CASH_UNKNOWN
    assert not_in_bulk([_line(PAYABLE, "5", "0", cash=False)]) is None
