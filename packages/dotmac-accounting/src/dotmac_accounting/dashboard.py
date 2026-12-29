"""What finance looks at first: the parts of accounting, on a page the company
may add any module's parts to."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.page_types import (
    Bars,
    Card,
    Dashboard,
    Latest,
    Series,
    nav_item,
    page_slot,
)
from dotmac_kernel.web_surfaces import LocalizedText, WebSurfaceContribution
from fastapi import APIRouter

from dotmac_accounting.contracts import JournalStatus, PeriodStatus


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"accounting.dashboard.{key}", default)


_JOURNALS = "accounting.journal"
_LEDGER = "accounting.posted_line"

FINANCE: Final = Dashboard(
    code="accounting.finance",
    title=_word("title", "Finance"),
    address="/finance",
    read="accounting.report.read",
    gathers=True,
    parts=(
        Latest(
            "to_approve",
            _word("to_approve", "Journals to approve"),
            _JOURNALS,
            {"status": JournalStatus.SUBMITTED.value},
            actions=("approve",),
        ),
        Latest(
            "to_post",
            _word("to_post", "Journals to post"),
            _JOURNALS,
            {"status": JournalStatus.APPROVED.value},
            actions=("post",),
        ),
        Card(
            "drafts",
            _word("drafts", "Draft journals"),
            _JOURNALS,
            {"status": JournalStatus.DRAFT.value},
        ),
        Latest(
            "open_months",
            _word("open_months", "Open months"),
            "accounting.fiscal_period",
            {"status": PeriodStatus.OPEN.value},
        ),
        Bars("journals", _word("journals", "Journals by status"), _JOURNALS, "status"),
        Series(
            "posted",
            _word("posted", "Posted, company currency"),
            _JOURNALS,
            over="posting_date",
            per="month",
            total="total_debit_functional",
            filters={"status": JournalStatus.POSTED.value},
            span=365,
        ),
        Series(
            "income",
            _word("income", "Income, company currency"),
            _LEDGER,
            over="posting_date",
            per="month",
            total="income",
            span=365,
        ),
        Series(
            "cost",
            _word("cost", "Cost, company currency"),
            _LEDGER,
            over="posting_date",
            per="month",
            total="cost",
            span=365,
        ),
        Bars(
            "cash",
            _word("cash", "Cash by account, company currency"),
            _LEDGER,
            "cash_account",
            total="net",
        ),
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, FINANCE)

SURFACE: Final = WebSurfaceContribution(
    code="dashboard",
    facet="staff_admin",
    routers=(router,),
    pages=(FINANCE.web_page,),
    navigation=(nav_item(FINANCE, order=199),),
    supported_ui_contract_versions=frozenset({1}),
)
