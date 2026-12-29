"""Payables' own parts of a dashboard: what waits for somebody. The company may
place them on a page that gathers (finance); each shows only to who may open its
list, and each action only to who may take it.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.page_types import (
    Card,
    Dashboard,
    Latest,
    nav_item,
    page_slot,
)
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"payables.dashboard.{key}", default)


_BILLS = "payables.supplier_bill"
_PAYMENTS = "payables.supplier_payment"

PAYABLES: Final = Dashboard(
    code="payables.overview",
    title=_word("title", "Payables"),
    address="/payables/overview",
    read="payables.supplier_bill.read",
    parts=(
        Latest(
            "bills_to_approve",
            _word("bills_to_approve", "Supplier bills to approve"),
            _BILLS,
            {"status": "waiting"},
            actions=("approve",),
        ),
        Card(
            "bill_drafts",
            _word("bill_drafts", "Supplier bills not finished"),
            _BILLS,
            {"status": "draft"},
        ),
        Latest(
            "payments_to_approve",
            _word("payments_to_approve", "Supplier payments to approve"),
            _PAYMENTS,
            {"status": "draft"},
            actions=("approve",),
        ),
        Latest(
            "payments_to_make",
            _word("payments_to_make", "Supplier payments to make"),
            _PAYMENTS,
            {"status": "approved"},
            actions=("pay",),
        ),
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, PAYABLES)

SURFACE: Final = WebSurfaceContribution(
    code="overview",
    facet="staff_admin",
    routers=(router,),
    pages=(PAYABLES.web_page,),
    navigation=(nav_item(PAYABLES, order=197),),
    supported_ui_contract_versions=frozenset({1}),
)
