"""Each module says whose customer accounts a portal person reaches."""

from __future__ import annotations

from dotmac_billing.customers_link import module as billing_customers
from dotmac_customers.manifest import module as customers
from dotmac_customers.points import PORTAL_ACCOUNTS_POINT, PORTAL_KEPT_POINT
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_reseller_management.manifest import module as reseller


def _said(module: object, point: str) -> list[object]:
    return [
        said.entry.target  # type: ignore[attr-defined]
        for said in module.contributions  # type: ignore[attr-defined]
        if said.point == point
    ]


def test_the_owner_of_each_link_contributes_it() -> None:
    assert [a for a, _ in _said(customers, PORTAL_ACCOUNTS_POINT)] == [CUSTOMER]
    assert [a for a, _ in _said(reseller, PORTAL_ACCOUNTS_POINT)] == [RESELLER]
    assert len(_said(billing_customers, PORTAL_KEPT_POINT)) == 1
