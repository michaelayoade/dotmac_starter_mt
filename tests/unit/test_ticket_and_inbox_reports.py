"""The ready reports name fields the tickets and conversations have."""

from __future__ import annotations

from dotmac_inbox.screens.ready_reports import VOLUME
from dotmac_reporting.figures import _OPERATIONS
from dotmac_ticketing.screens.ready_reports import READY_REPORTS
from dotmac_ticketing.screens.tickets import TICKETS


def test_each_total_is_one_reporting_can_make() -> None:
    for report in READY_REPORTS:
        assert {total.operation for total in report.shape.totals} <= set(_OPERATIONS)


def test_each_report_names_columns_of_its_list() -> None:
    names = {column.name for column in TICKETS.data.columns}
    for report in READY_REPORTS:
        shape = report.shape
        wanted = (*shape.columns, *shape.group_by, *(t.column for t in shape.totals))
        assert set(wanted) <= names
    assert VOLUME.shape.group_by == ("channel", "status")
