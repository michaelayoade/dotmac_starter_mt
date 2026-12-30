"""For the architect's money reading. A claim of 100 in another currency booked
at 1500 (150000) and paid at 1600: the payment line names what it pays off, so
the ledger books 10000 to currency gain and loss and what is owed ends at 0.
Before: paid at 1500 whatever the day, the difference unbooked."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_expenses import booking_claims


def test_the_payment_names_what_it_pays_off() -> None:
    owed, liability = str(uuid4()), uuid4()
    consequence = SimpleNamespace(
        posting_date=date(2026, 2, 1),
        currency_code="USD",
        entries=(
            SimpleNamespace(
                account_ref=owed,
                debit=Decimal(100),
                credit=Decimal(0),
                dimension_refs=(),
            ),
            SimpleNamespace(
                account_ref=str(uuid4()),
                debit=Decimal(0),
                credit=Decimal(100),
                dimension_refs=(),
            ),
        ),
    )

    entry = booking_claims.entry_of(
        consequence, Decimal(1600), {owed: ("expenses", "claim", liability)}
    )

    assert entry.rate == Decimal(1600)
    assert [line.settles for line in entry.lines] == [
        ("expenses", "claim", liability),
        None,
    ]
    assert entry.lines[0].debit * (Decimal(1500) - entry.rate) == Decimal(-10000)
