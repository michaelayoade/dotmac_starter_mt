"""An asset that leaves is written off up to its leaving, by the setting."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_assets.actions import _missing_write_off, _sale_lacks


def _book(**more: object) -> SimpleNamespace:
    # cost 1,200,000; 48 months; rest 120,000; written off up to January
    return SimpleNamespace(
        **{
            "status": "active",
            "written_through": date(2030, 1, 1),
            "cost": Decimal(1200000),
            "written_off": Decimal(135000),
            "residual_value": Decimal(120000),
            "months": 48,
            "months_taken": 6,
            "method": "straight_line",
            "currency_code": "NGN",
            **more,
        }
    )


@pytest.mark.parametrize(
    "how,amount,months",
    [
        ("none", "22500.00", 1),
        ("month", "45000.00", 2),
        ("days", "31209.68", 2),
    ],
)
def test_ended_months_then_the_month_of_leaving(
    how: str, amount: str, months: int
) -> None:
    taken = _missing_write_off(_book(), date(2030, 3, 12), how)

    assert taken == (Decimal(amount), months)


def test_a_month_already_run_is_not_taken_again() -> None:
    book = _book(written_through=date(2030, 3, 1))

    assert _missing_write_off(book, date(2030, 3, 12), "month") == (Decimal(0), 0)


def test_a_sale_names_its_invoice() -> None:
    sale = SimpleNamespace(invoice_ref=" ", selling_costs=Decimal(0))

    assert _sale_lacks(sale) == "Say the invoice or receipt of the sale."
