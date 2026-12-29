"""Letting a person in, what a reseller may do, and the customer made from a
request (not run)."""

from __future__ import annotations

import pytest
from dotmac_reseller_management import service
from dotmac_reseller_management.handling import MAKE_CUSTOMER
from dotmac_reseller_management.letting_in import LET_IN


def test_a_code_no_road_asks_stops_the_module() -> None:
    service.check_may_do()
    with pytest.raises(RuntimeError, match="reseller.money.pay"):
        service.check_may_do((*service.MAY_DO, "reseller.money.pay"))


def test_letting_in_needs_the_right_to_make_sign_ins_too() -> None:
    assert set(LET_IN.rights) == {
        "reseller_management.member.change",
        "reseller_management.member.sign_in",
    }


def test_making_the_customer_needs_the_customers_own_right() -> None:
    assert "customers.manage" in MAKE_CUSTOMER.rights
