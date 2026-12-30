"""Figures between applications: what may leave and what is taken. Not run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import return_figures
from dotmac_compliance_reporting import figure_share, other_figures
from dotmac_kernel.measures import Measure


@pytest.mark.parametrize(
    ("today", "lengths", "found"),
    [
        (
            date(2027, 1, 6),
            "quarter, year",
            [
                (date(2026, 10, 1), date(2026, 12, 31)),
                (date(2026, 1, 1), date(2026, 12, 31)),
            ],
        ),
        # not yet the days after the end
        (date(2027, 1, 4), "quarter", [(date(2026, 7, 1), date(2026, 9, 30))]),
        (date(2027, 3, 10), "month", [(date(2027, 2, 1), date(2027, 2, 28))]),
    ],
)
def test_which_periods_are_said(today, lengths, found) -> None:
    assert figure_share.ended(today, lengths, 5) == found


def test_a_measure_about_a_person_never_leaves(monkeypatch) -> None:
    per_person = Measure(
        "x.tickets", "Tickets", "Tickets.", "x.data", "count", "count", None
    )
    monkeypatch.setattr(figure_share, "measures", lambda: (per_person,))

    said = figure_share._figure(
        None, uuid4(), None, "x.tickets", date(2026, 1, 1), date(2026, 3, 31)
    )

    assert (said["value"], said["left_out"]) == (
        None,
        "only totals of the company leave",
    )


def test_only_totals_are_fields() -> None:
    assert set(figure_share._FIELDS) == {
        "code",
        "label",
        "meaning",
        "value",
        "earlier",
        "currency",
        "first",
        "last",
        "left_out",
        "worked_out_at",
        "books_seen_to",
    }
    assert not any(m.person or m.team for m in return_figures.MEASURES)


class Db:
    def __init__(self):
        self.added = []

    def scalar(self, _statement):
        return None

    def add(self, row):
        self.added.append(row)

    def flush(self):
        pass


def test_a_figure_without_a_value_stays_without() -> None:
    db = Db()
    sent = dict.fromkeys(figure_share._FIELDS)
    sent |= {
        "code": "accounting.revenue",
        "first": "2026-10-01",
        "last": "2026-12-31",
        "left_out": "nothing booked",
    }
    record = SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        payload={"source_application": "fin", "id": "f1", "record": sent},
    )

    other_figures.take(db, record)

    (row,) = db.added
    assert (row.value, row.left_out, row.first) == (
        None,
        "nothing booked",
        date(2026, 10, 1),
    )
