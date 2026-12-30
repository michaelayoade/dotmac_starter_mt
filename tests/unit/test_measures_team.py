"""Who leads a team reads one figure of everybody's lines, by a right of its own,
and only of the people the loaded modules say they lead today."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel import measures, waiting
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.measures import (
    TEAM_FIGURES_RIGHT,
    Behind,
    Measure,
    MeasureRefused,
    Reading,
)
from dotmac_kernel.waiting import MyTeam, WorkTeam

PERIOD = {"first": date(2026, 3, 1), "last": date(2026, 3, 31), "zone": UTC}
MEASURE = Measure(
    "a.hours", "Hours", "Hours to solve.", "a.lines", "median", "hours", False, "hours"
)
LEAD = uuid.uuid4()
ONE, TWO, COLLEAGUE = (uuid.UUID(c * 32) for c in "abc")
DATA = SimpleNamespace(
    code="a.lines", dated=True, permission="a.read", sees_all="a.read_all"
)
LINES = {ONE: (1, 2), TWO: (30,), COLLEAGUE: (500,)}
CTX = SimpleNamespace(db=None, tenant_id=uuid.uuid4(), actor_id=str(LEAD))


def _viewer(*rights: str, person: uuid.UUID = LEAD) -> Viewer:
    return Viewer(person, lambda right: right in rights, STAFF)


@pytest.fixture
def team(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, bool]]:
    """``read``, saying whom it was asked for and with whose eyes."""
    asked: list[tuple[Any, bool]] = []

    def read(db, tenant, viewer, code, *, person_id=None, team_id=None, **days):
        asked.append((person_id, viewer.holds(DATA.sees_all)))
        lines = tuple(
            Behind(
                "x", str(n), datetime(2026, 3, 2, tzinfo=UTC), Decimal(n), None, None
            )
            for n in LINES[person_id]
        )
        return Reading(MEASURE, None, len(lines), lines)

    monkeypatch.setattr(measures, "measures", lambda: (MEASURE,))
    monkeypatch.setattr(measures, "installed_datasets", lambda: (DATA,))
    monkeypatch.setattr(measures, "read", read)
    monkeypatch.setattr(
        measures,
        "my_team",
        lambda ctx: MyTeam(
            people=frozenset({ONE, TWO, COLLEAGUE}), led=frozenset({ONE, TWO})
        ),
    )
    return asked


def _read(viewer: Viewer) -> Reading:
    return measures.read_team(CTX, viewer, "a.hours", **PERIOD)


def test_the_lead_reads_only_those_they_lead(team: list[tuple[Any, bool]]) -> None:
    found = _read(_viewer("a.read", TEAM_FIGURES_RIGHT))
    # one figure: not the middle of 1.5 and 30, and not the colleague's
    assert (found.value, found.number) == (Decimal(2), 3)
    assert team == [(ONE, True), (TWO, True)]


@pytest.mark.parametrize(
    "viewer",
    [
        _viewer("a.read"),
        _viewer(TEAM_FIGURES_RIGHT),
        _viewer("a.read", TEAM_FIGURES_RIGHT, person=uuid.uuid4()),
    ],
    ids=["no team right", "no right to the data", "another than who asks"],
)
def test_who_may_not(team: list[tuple[Any, bool]], viewer: Viewer) -> None:
    with pytest.raises(MeasureRefused):
        _read(viewer)
    assert team == []


def test_leading_nobody_is_no_figure(
    team: list[tuple[Any, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = MyTeam(people=frozenset({ONE}))
    monkeypatch.setattr(measures, "my_team", lambda ctx: mine)
    with pytest.raises(MeasureRefused):
        _read(_viewer("a.read", TEAM_FIGURES_RIGHT))
    assert team == []


def test_being_in_a_team_is_not_leading_it(monkeypatch: pytest.MonkeyPatch) -> None:
    said = (
        WorkTeam("a", people=lambda ctx: [LEAD, COLLEAGUE]),
        WorkTeam("b", leads=lambda ctx: [LEAD, ONE], leads_teams=lambda ctx: ["t"]),
    )
    monkeypatch.setattr(waiting, "active_contributions", lambda point: said)
    found = waiting.my_team(CTX)
    assert (found.people, found.led, found.led_teams) == (
        frozenset({COLLEAGUE}),
        frozenset({ONE}),
        frozenset({"t"}),
    )


def test_who_has_left_is_led_by_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    said = (
        WorkTeam("a", leads=lambda ctx: [ONE, TWO]),
        WorkTeam("b", gone=lambda ctx, people: {TWO}),
    )
    monkeypatch.setattr(waiting, "active_contributions", lambda point: said)
    assert waiting.my_team(CTX).led == frozenset({ONE})
