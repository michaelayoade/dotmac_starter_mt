"""A preview of a money button writes its amounts in figures."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_billing import money_buttons
from dotmac_kernel.testing.stand_ins import stand_in


def test_a_preview_writes_its_amounts(monkeypatch) -> None:
    invoice = SimpleNamespace(id=uuid4(), currency="NGN", minor_units=2)
    monkeypatch.setattr(
        money_buttons, "_row", stand_in(money_buttons._row, lambda *a: invoice)
    )
    monkeypatch.setattr(
        money_buttons,
        "_withheld_standing",
        stand_in(
            money_buttons._withheld_standing,
            lambda *a: [SimpleNamespace(amount_delta=Decimal("5"))],
        ),
    )
    worked = money_buttons._reverse_works(None, str(invoice.id), {})
    assert worked.rows == (("Owed again", money_buttons._said(Decimal("5"), 2)),)
    assert "5" in str(worked.rows[0][1])
