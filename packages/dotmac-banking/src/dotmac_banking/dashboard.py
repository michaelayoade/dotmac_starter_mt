"""Banking's own parts of a dashboard. The company may place them on a page
that gathers."""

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
    return LocalizedText(f"banking.dashboard.{key}", default)


def _by_month(key: str, default: str, total: str) -> Series:
    return Series(
        key,
        _word(key, default),
        "banking.statement",
        over="period_end",
        per="month",
        total=total,
        span=365,
        unknown=True,  # a month with no statement is not a month with no money
    )


BANKING: Final = Dashboard(
    code="banking.overview",
    title=_word("title", "Banking"),
    address="/banking/overview",
    read="banking.statement.read",
    parts=(
        Latest(
            "to_approve",
            _word("to_approve", "Reconciliations to approve"),
            "banking.reconciliation",
            {"status": "prepared"},
            actions=("approve",),
        ),
        Card(
            "doubtful",
            _word("doubtful", "Doubtful lines"),
            "banking.statement_line",
            {"check_state": "doubtful"},
        ),
        _by_month("money_in", "Money in, by statement", "total_credits"),
        _by_month("money_out", "Money out, by statement", "total_debits"),
    ),
)

router = APIRouter(tags=["web"])
page_slot(router, BANKING)

SURFACE: Final = WebSurfaceContribution(
    code="overview",
    facet="staff_admin",
    routers=(router,),
    pages=(BANKING.web_page,),
    navigation=(nav_item(BANKING, order=198),),
    supported_ui_contract_versions=frozenset({1}),
)
