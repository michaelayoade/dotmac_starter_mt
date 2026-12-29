"""A figure of another application counts only while its connection is current.
Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import other_figures

NOW = datetime(2027, 1, 10, tzinfo=UTC)
PERIOD = (date(2026, 10, 1), date(2026, 12, 31))


def _row(connection, value="100", currency="NGN", **stamps):
    said = {"worked_out_at": NOW, "books_seen_to": NOW.date(), "last": PERIOD[1]}
    return SimpleNamespace(
        installation_id=connection,
        value=value,
        currency=currency,
        left_out=None,
        **{**said, **stamps},
    )


def _line(monkeypatch, rows, on):
    monkeypatch.setattr(other_figures, "current", lambda *a: on)
    monkeypatch.setattr(other_figures, "max_age", lambda *a: timedelta(hours=24))
    db = SimpleNamespace(scalars=lambda query: SimpleNamespace(all=lambda: rows))
    return other_figures.line_of(db, uuid4(), "fin", "accounting.revenue", *PERIOD, NOW)


def test_a_connection_that_is_not_current_gives_no_figure(monkeypatch) -> None:
    assert _line(monkeypatch, [_row(uuid4())], set()) == (
        None,
        other_figures.LAST_KNOWN,
    )


def test_the_replaced_connections_row_is_passed_over(monkeypatch) -> None:
    old, new = _row(uuid4(), "90"), _row(uuid4(), "100")

    assert _line(monkeypatch, [old, new], {new.installation_id}) == (new, "")


@pytest.mark.parametrize("other", [("101", "NGN"), ("100", "USD")])
def test_two_current_connections_that_differ_give_none(monkeypatch, other) -> None:
    one, two = _row(uuid4()), _row(uuid4(), *other)

    row, why = _line(
        monkeypatch, [one, two], {one.installation_id, two.installation_id}
    )

    assert row is None and "different" in why


def test_nothing_received_is_said_so(monkeypatch) -> None:
    assert _line(monkeypatch, [], {uuid4()}) == (None, "not received")


@pytest.mark.parametrize(
    "stamps",
    [
        {"worked_out_at": NOW - timedelta(hours=25)},  # the sender stands still
        {"books_seen_to": PERIOD[1]},  # looked at before the period was over
        {"worked_out_at": None},
    ],
)
def test_a_figure_not_lately_worked_out_is_never_final(monkeypatch, stamps) -> None:
    row = _row(uuid4(), **stamps)

    said, why = _line(monkeypatch, [row], {row.installation_id})

    assert said is None and why.startswith("not up to date since")
