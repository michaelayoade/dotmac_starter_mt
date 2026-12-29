"""The pay summaries are reports over the posted payslip lines. Not run."""

from __future__ import annotations

from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_payroll.manifest import module
from dotmac_payroll.statutory import DEDUCTION_LINES


def test_summaries_group_by_fields_of_the_lines() -> None:
    reports = [c.entry for c in module.contributions if c.point == REPORTS_POINT]
    held = {column.name for column in DEDUCTION_LINES.columns}
    assert {r.code for r in reports} == {
        "payroll.by_component",
        "payroll.by_department",
    }
    assert all(set(r.shape.group_by) <= held for r in reports)
