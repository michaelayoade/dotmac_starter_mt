"""Staff numbers leave only once confirmed, whole, and stay put. Written new,
not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import figure_share, headcount

PERIOD = (date(2026, 10, 1), date(2026, 12, 31))
NOW = datetime(2027, 1, 10, tzinfo=UTC)


def _share(part, value="3"):
    return SimpleNamespace(
        part=part,
        value=value,
        earlier=None,
        total=3,
        left_out=None,
        said_value=value,
        said_earlier=None,
    )


def _publish(monkeypatch, rows, counted):
    added: list = []
    monkeypatch.setattr(headcount, "_shared", lambda *a, **k: rows)
    headcount.publish(SimpleNamespace(add=added.append), uuid4(), *PERIOD, counted)
    return added


def test_a_group_gone_says_nought_and_a_new_one_was_nought(monkeypatch) -> None:
    old = _share("a")

    (new,) = _publish(monkeypatch, [old], {"b": 3})

    assert (old.value, old.earlier, old.total) == ("0", "3", 3)
    assert (new.part, new.value, new.earlier) == ("b", "3", "0")


def test_the_same_count_again_is_not_restated(monkeypatch) -> None:
    row = _share("a")

    _publish(monkeypatch, [row], None)
    assert (row.value, row.total) == (None, None)
    _publish(monkeypatch, [row], {"a": 3})

    assert (row.value, row.earlier) == ("3", None)


@pytest.mark.parametrize(
    ("statements", "why"),
    [([], "not been counted"), ([SimpleNamespace(confirmed=False)], "confirmed")],
)
def test_no_file_line_before_it_is_confirmed(monkeypatch, statements, why) -> None:
    monkeypatch.setattr(headcount, "_of_period", lambda *a: statements)

    rows, said = headcount.own_lines(None, uuid4(), *PERIOD)

    assert rows == [] and why in said


def test_a_group_that_has_not_arrived_is_a_hole(monkeypatch) -> None:
    connection = uuid4()
    row = SimpleNamespace(
        installation_id=connection, part="a", value=2, total=3, left_out=None
    )
    monkeypatch.setattr(headcount, "current", lambda *a: {connection})
    db = SimpleNamespace(scalars=lambda query: SimpleNamespace(all=lambda: [row]))

    rows, why = headcount.other_lines(db, uuid4(), "hr", *PERIOD, NOW)

    assert rows == [] and "not all groups" in why


def test_the_figures_list_never_carries_headcount(monkeypatch) -> None:
    from dotmac_people.headcount import MEASURE

    monkeypatch.setattr(figure_share, "measures", lambda: (MEASURE,))

    said = figure_share._figure(None, uuid4(), None, MEASURE.code, *PERIOD)

    assert said["value"] is None and "own list" in said["left_out"]
