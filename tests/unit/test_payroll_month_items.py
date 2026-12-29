"""What payroll contributes to the month's "Still open" list."""

from __future__ import annotations

from dotmac_payroll.manifest import module


def test_payroll_says_runs_and_deductions_are_open() -> None:
    found = {
        c.entry.code: c.entry.target
        for c in module.contributions
        if c.point == "accounting.month_open_items"
    }
    assert set(found) == {"payroll_runs", "payroll_deductions"}
    assert found["payroll_runs"].right == "payroll.run.read"
    assert found["payroll_deductions"].right == "payroll.statutory.pay"
    assert {item.level.default for item in found.values()} == {"warn"}
