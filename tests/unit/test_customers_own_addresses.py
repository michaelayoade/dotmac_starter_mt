"""A customer reads of an address what it takes to choose one, and no more."""

from __future__ import annotations

from dotmac_customers.pages import _ADDRESS_DATA
from dotmac_kernel.web_surfaces import CUSTOMER


def test_a_customer_is_given_the_street_lines_and_nothing_else() -> None:
    reader = _ADDRESS_DATA.reader
    given = {
        name
        for name, item in {**reader.fields, **reader.answered}.items()
        if CUSTOMER in item.column.to
    }
    assert given == {"house_number", "street", "postcode"}


def test_only_their_own_addresses_in_use() -> None:
    (shown,) = _ADDRESS_DATA.reader.shown_to
    assert shown.audience == CUSTOMER
    assert shown.account is not None
    assert shown.only
