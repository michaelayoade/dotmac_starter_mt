"""A kept order keeps what a line pays off, so a late booking still knows it."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from dotmac_kernel import booking


def test_what_a_line_pays_off_is_kept_and_only_where_said() -> None:
    paid = uuid4()
    entry = booking.Entry(
        date(2026, 6, 1),
        "USD",
        (
            booking.Line(role="cash", debit=Decimal(10)),
            booking.Line(
                role="receivable",
                credit=Decimal(10),
                settles=("billing", "posting", paid),
            ),
        ),
    )
    kept = {line[0]: line for line in booking._as_said(entry)["lines"]}
    assert len(kept["role:cash"]) == 5
    assert kept["role:receivable"][5] == ["billing", "posting", str(paid)]
