"""Figures by person and the history of missed deadlines. Not run."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_inbox.screens.staff_figures import BY_PERSON as INBOX_REPORT
from dotmac_inbox.screens.staff_figures import STAFF_FIGURES as INBOX_FIGURES
from dotmac_kernel.datasets import ListedRows
from dotmac_support_flows.breaches import BREACHES, HISTORY
from dotmac_ticketing.screens.staff_figures import BY_PERSON, STAFF_FIGURES


def test_other_peoples_figures_ask_a_right_of_their_own() -> None:
    assert STAFF_FIGURES.sees_all == "ticketing.staff_figures"
    assert INBOX_FIGURES.sees_all == "inbox.staff_figures"
    # anyone who reads may ask, and is answered their own lines
    assert STAFF_FIGURES.permission == "ticketing.read"
    assert INBOX_FIGURES.permission == "inbox.read"


def test_the_reports_name_fields_their_data_has() -> None:
    for report, data in (
        (BY_PERSON, STAFF_FIGURES),
        (INBOX_REPORT, INBOX_FIGURES),
        (HISTORY, BREACHES),
    ):
        names = {column.name for column in data.columns}
        shape = report.shape
        assert shape.dataset == data.code
        assert set(shape.columns) <= names and set(shape.group_by) <= names
        assert {total.column for total in shape.totals} <= names


def test_listed_rows_page_by_their_id() -> None:
    reader = ListedRows(lambda db, scope, query: [{"id": "b"}, {"id": "a"}])
    query = SimpleNamespace(ids=(), after=None, limit=1, columns=("id",))
    first = reader.page(None, None, query)
    assert (first.rows, first.next) == ([{"id": "a"}], "a")
    assert reader.count(None, None, query) == 2
