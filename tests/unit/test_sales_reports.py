"""Every ready-made figure names columns its list offers to a report."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_sales.definitions import LEAD, ORDER, QUOTE
from dotmac_sales.reports import READY_REPORTS


def test_every_report_column_is_offered_to_files() -> None:
    lists = {r.data.code: r.data for r in (LEAD, QUOTE, ORDER)}
    for report in READY_REPORTS:
        shape = report.shape
        data = lists[shape.dataset]
        for name in (*shape.group_by, *(t.column for t in shape.totals)):
            assert data.allows(name, Use.FILE), (report.code, name)
        for name in (*shape.filters, shape.by_date):
            assert not name or name in data.filters, (report.code, name)
