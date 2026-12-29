"""A report over a list with no period of its own is cut by a named date field."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_kernel.report_declarations import ReportShape
from dotmac_reporting.errors import ReportingRefused
from dotmac_reporting.figures import cut_by, on_dates

TODAY = date(2026, 3, 17)
LIST = SimpleNamespace(
    code="made.up", dated=False, filters=(SimpleNamespace(name="started_on"),)
)


def test_no_period_given_shows_this_month_so_far() -> None:
    shape = ReportShape("made.up", by_date="started_on")
    filters, asked, shown = on_dates(LIST, shape, None, TODAY)
    assert filters == {"started_on": "2026-03-01..2026-03-17"}
    assert asked is None
    assert shown == (date(2026, 3, 1), TODAY)


def test_a_field_the_list_cannot_filter_gives_no_period() -> None:
    shape = ReportShape("made.up", by_date="closed_on")
    assert cut_by(LIST, shape) == ""
    assert on_dates(LIST, shape, None, TODAY) == ({}, None, None)
    with pytest.raises(ReportingRefused, match="by date"):
        on_dates(LIST, shape, (TODAY, TODAY), TODAY)
