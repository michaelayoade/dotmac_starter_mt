"""The ready reports of performance, run where reporting is on. They count and
group; nobody is ranked."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.report_declarations import ReportDefinition, ReportShape

READY: Final = (
    ReportDefinition(
        "performance.appraisals_by_department",
        "Appraisals by department",
        ReportShape("performance.appraisal", group_by=("department_id", "status")),
    ),
    ReportDefinition(
        "performance.ratings",
        "Ratings by round",
        ReportShape("performance.appraisal", group_by=("round_id", "rating")),
    ),
    ReportDefinition(
        "performance.goals_reached",
        "Goals reached",
        ReportShape("performance.goal", group_by=("status",)),
    ),
    ReportDefinition(
        "performance.results_over_time",
        "Results over time",
        ReportShape("performance.appraisal", group_by=("round_id", "status")),
    ),
)

__all__ = ["READY"]
