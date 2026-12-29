"""A supplier's terms fill a bill; ageing follows the due day. Not run."""

from __future__ import annotations

from decimal import Decimal

from dotmac_payables.supplier_reports import _bucket


def test_a_bill_ages_from_the_day_after_it_was_due() -> None:
    assert [_bucket(d) for d in (0, 1, 30, 31, 90, 91)] == [
        "not_due",
        "days_30",
        "days_30",
        "days_60",
        "days_90",
        "older",
    ]


def test_a_bill_line_is_offered_once_to_its_project_and_vehicle() -> None:
    from dotmac_payables.supplier_reports import _summed

    rows = [("NGN", Decimal(2), Decimal("10.00"), None)] * 2
    assert _summed(rows) == [("NGN", Decimal("40.00"))]
