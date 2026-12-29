"""What one order line costs, with a discount and VAT together (D-374). New
tests, unrun; made-up figures.

A quote's VAT is added on top of the discounted price (exclusive). What a line
stores, ``amount``, includes it (inclusive). One rule reads the price back."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from dotmac_sales.handover import net
from dotmac_sales.service import _recalculate


def _line(quantity: str, price: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), quantity=Decimal(quantity), unit_price=Decimal(price)
    )


def test_discount_is_taken_off_once_and_vat_is_no_part_of_the_price() -> None:
    quote = SimpleNamespace(
        lines=[_line("2", "100.00"), _line("1", "50.00")],
        discount_type="percentage",
        discount_value=Decimal("10"),
        tax_rate=Decimal("7.5"),
        tax_by_hand=False,
        tax_total=None,
    )
    _recalculate(quote)  # type: ignore[arg-type]
    first, second = quote.lines
    # exclusive: the price billing is given, to which it adds the VAT
    assert (net(first), net(second)) == (Decimal("180.00"), Decimal("45.00"))
    assert first.tax_amount + second.tax_amount == quote.tax_total
    # inclusive: what the invoice must come to
    assert (first.amount, second.amount) == (Decimal("193.50"), Decimal("48.38"))
    assert first.amount + second.amount == quote.total
