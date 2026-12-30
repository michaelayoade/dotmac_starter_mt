"""Billing's own parts of a dashboard. The company may place them on a page that
gathers (finance); each shows only to who may open its list.

No money total is added up here: an invoice later voided and a payment later
returned still stand in their lists. What is owed and received, corrected for
both, is in billing's reports, which stand on the same page.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.page_types import (
    Card,
    Dashboard,
    Latest,
    Series,
    nav_item,
    page_slot,
)
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"billing.dashboard.{key}", default)


BILLING: Final = Dashboard(
    code="billing.overview",
    title=_word("title", "Billing"),
    address="/billing/overview",
    read="billing.invoice.read",
    parts=(
        Latest(
            "drafts",
            _word("drafts", "Invoices to issue"),
            "billing.invoice_draft",
            {"status": "draft"},
            actions=("issue",),
        ),
        Card(
            "drafts_count",
            _word("drafts_count", "Invoice drafts"),
            "billing.invoice_draft",
            {"status": "draft"},
        ),
        Latest("invoices", _word("invoices", "Invoices"), "billing.invoice"),
        Latest("payments", _word("payments", "Payments"), "billing.payment"),
        Series(
            "issued",
            _word("issued", "Invoices issued, number (voided too)"),
            "billing.invoice",
            over="issued_at",
            per="month",
            span=365,
        ),
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, BILLING)

SURFACE: Final = WebSurfaceContribution(
    code="overview",
    facet="staff_admin",
    routers=(router,),
    pages=(BILLING.web_page,),
    navigation=(nav_item(BILLING, order=196),),
    supported_ui_contract_versions=frozenset({1}),
)
