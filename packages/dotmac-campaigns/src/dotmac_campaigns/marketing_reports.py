"""The campaigns' ready-made figures. Budgets of two currencies stay apart."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total

from dotmac_campaigns.marketing_results import RESULT_FIGURES

__all__ = ["READY_REPORTS"]

READY_REPORTS: Final = (
    ReportDefinition(
        "campaigns.results",
        "Campaign results, counted by link code",
        ReportShape(
            "campaigns.marketing_campaign",
            columns=(
                "name",
                "status",
                "budget_currency",
                "budget_amount",
                *(name for name, _ in RESULT_FIGURES),
            ),
        ),
    ),
    ReportDefinition(
        "campaigns.budgets",
        "Planned budgets by status",
        ReportShape(
            "campaigns.marketing_campaign",
            group_by=("status", "budget_currency"),
            totals=(Total("budget_amount"),),
        ),
    ),
)
