"""A kept order comes back as the entry that was asked."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from dotmac_accounting.kept import entry_of
from dotmac_kernel.booking import Entry, KeptOrder, Line, _as_said


def test_a_kept_order_is_the_entry_that_was_asked() -> None:
    account, dimension, value, paid = (uuid.uuid4() for _ in range(4))
    asked = Entry(
        date(2026, 3, 4),
        "USD",
        (
            Line(account, debit=Decimal("12.50")),
            Line(
                role="payable",
                credit=Decimal("12.50"),
                dimensions=((dimension, value),),
                keys=(("tax", "vat"),),
                settles=("payables", "bill", paid),
            ),
        ),
        Decimal("1500"),
    )
    order = KeptOrder(
        "payables", uuid.uuid4(), "payment", uuid.uuid4(), _as_said(asked)
    )
    assert _as_said(entry_of(order)) == _as_said(asked)
