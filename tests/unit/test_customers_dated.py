"""A customer has a first day and, once closed, a day of ending."""

from __future__ import annotations

from dotmac_customers import service
from dotmac_customers.models import CustomerAccount
from dotmac_customers.resource import ACCOUNT


def test_both_days_are_columns_and_filters_of_the_customers_list() -> None:
    for name in ("customer_since", "closed_on"):
        assert name in {column.name for column in ACCOUNT.data.columns}
        assert name in {item.name for item in ACCOUNT.data.filters}


def test_a_range_may_be_open_at_either_end() -> None:
    column = CustomerAccount.customer_since
    assert len(service._on_days(column, "2026-01-01..2026-01-31")) == 2
    assert len(service._on_days(column, "2026-01-01..")) == 1
    assert len(service._on_days(column, "2026-01-01")) == 2
