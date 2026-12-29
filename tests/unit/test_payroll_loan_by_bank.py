"""A loan paid by a bank file: the entry is the command's booking."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from dotmac_payroll import books


def test_the_payout_credits_the_paying_bank_account() -> None:
    loan = SimpleNamespace(principal=Decimal(500), currency_code="NGN")
    paid_from = uuid.uuid4()
    entry = books.payout_entry(loan, day=date(2026, 8, 1), from_account=paid_from)
    owed, paid = entry.lines
    assert (owed.role, owed.debit) == (books.STAFF_LOANS, Decimal(500))
    assert (paid.account_id, paid.credit) == (paid_from, Decimal(500))
