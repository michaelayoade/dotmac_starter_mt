"""The pipeline's ready-made figures, over sales' own lists."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total

from dotmac_sales.forecast import EXPECTATION_REPORT

#: Amounts are never added across currencies: each is grouped by its own.
READY_REPORTS: Final = (
    EXPECTATION_REPORT,
    ReportDefinition(
        "sales.leads_by_stage",
        "Leads by stage",
        ReportShape(
            "sales.lead",
            group_by=("status", "stage_name", "currency"),
            totals=(Total("estimated_value"),),
        ),
    ),
    ReportDefinition(
        "sales.leads_by_source",
        "Leads by source",
        ReportShape("sales.lead", group_by=("source", "status")),
    ),
    ReportDefinition(
        "sales.customers_by_source",
        "Customers by source",
        ReportShape("customers.account", group_by=("came_by",)),
    ),
    ReportDefinition(
        "sales.value_won",
        "Value won",
        # the accepted money of the lines that weren't cancelled
        ReportShape(
            "sales.won_line",
            filters={"standing": "yes"},
            group_by=("currency",),
            totals=(Total("money"),),
            by_date="at",
        ),
    ),
    ReportDefinition(
        "sales.quotes_by_status",
        "Quotes by status",
        ReportShape(
            "sales.quote",
            group_by=("status", "currency"),
            totals=(Total("total"),),
        ),
    ),
    ReportDefinition(
        "sales.orders_by_status",
        "Sales orders by status",
        ReportShape(
            "sales.order",
            group_by=("status", "currency"),
            totals=(Total("total"),),
        ),
    ),
)
