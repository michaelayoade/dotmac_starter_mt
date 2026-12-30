"""What buying and the store say is open at month end. Not run."""

from __future__ import annotations

import pytest
from dotmac_inventory.month import MONTH_ITEMS as STORE
from dotmac_payables.month import MONTH_ITEMS as BILLS
from dotmac_procurement import ports
from dotmac_procurement.month import MONTH_ITEMS as BUYING


@pytest.mark.parametrize("item", [STORE, BILLS, BUYING])
def test_each_kind_warns_until_the_company_says_otherwise(item) -> None:
    target = item.target

    assert target.level.default == "warn"
    assert target.level.allowed == {"nothing", "warn", "block"}
    assert target.right.endswith(".read")


def test_nothing_is_unbilled_where_no_module_takes_bills(monkeypatch) -> None:
    monkeypatch.setattr(ports, "_billed", None)

    assert BUYING.target.open_in(None, None, None, None) == []
