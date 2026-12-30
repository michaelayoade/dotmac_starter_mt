"""A reference paid and not booked stands in the way of a month's close."""

from __future__ import annotations

from dotmac_payments.manifest import module
from dotmac_payments.month import MONTH_ITEMS, MONTH_REFERENCES


def test_accounting_hears_of_unbooked_references() -> None:
    assert "accounting" in module.works_with
    assert any(
        item.point == "accounting.month_open_items" and item.entry is MONTH_ITEMS
        for item in module.contributions
    )


def test_by_default_it_warns_and_does_not_block() -> None:
    assert MONTH_REFERENCES.default == "warn"
    assert MONTH_ITEMS.target.right == "payments.reference.read"
