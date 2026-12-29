"""Ready-made statements: an organisation may change, hide or put back each."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
)


def _statement(name: str, label: str, *columns: str) -> Contribution:
    code = f"accounting.{name}"
    return Contribution(
        REPORTS_POINT,
        ReportDefinition(code, label, ReportShape(code, columns=columns)),
    )


_LEDGER = ("code", "date", "journal", "description", "debit", "credit", "balance")

READY: Final = (
    _statement("balance_sheet", "Balance sheet", "line", "amount"),
    _statement(
        "profit_and_loss", "Profit and loss", "group", "code", "account", "amount"
    ),
    _statement("trial_balance", "Trial balance", "code", "account", "debit", "credit"),
    _statement("cash_flow", "Cash flow", "line", "amount", "previous", "last_year"),
    _statement("cash_book", "Cash book", *_LEDGER),
    _statement(
        "changes_in_equity",
        "Changes in equity",
        "code",
        "line",
        "opening",
        "result_of_period",
        "other_income",
        "other_changes",
        "closed_over",
        "closing",
    ),
    _statement(
        "management_accounts",
        "Management accounts",
        "group",
        "code",
        "account",
        "this_month",
        "year_to_date",
        "last_year",
        "budget",
        "against_budget",
    ),
    # every posted line of the period, by day and journal
    Contribution(
        REPORTS_POINT,
        ReportDefinition(
            "accounting.journal_day_book",
            "Journal day book",
            ReportShape(
                "accounting.posted_line",
                columns=(
                    "posting_date",
                    "journal",
                    "account_code",
                    "account",
                    "description",
                    "debit",
                    "credit",
                ),
            ),
        ),
    ),
)

__all__ = ["READY"]
