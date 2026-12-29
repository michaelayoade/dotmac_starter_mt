"""Ticket reports that stand ready: what is open and how old, and how long
answering and solving take."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total

_TICKETS: Final = "ticketing.ticket"

READY_REPORTS: Final = (
    ReportDefinition(
        "ticketing.open_now",
        "Open tickets: age and due time",
        ReportShape(
            _TICKETS,
            filters={"running": "open"},
            columns=(
                "number",
                "title",
                "priority",
                "assignee",
                "due",
                "late",
                "age_hours",
            ),
        ),
    ),
    ReportDefinition(
        "ticketing.answer_times",
        "Hours to first answer and to solve, summed by priority",
        ReportShape(
            _TICKETS,
            group_by=("priority",),
            # each line carries its count: the average is the sum over it
            totals=(Total("first_answer_hours"), Total("solved_hours")),
            by_date="created_at",
        ),
    ),
)
