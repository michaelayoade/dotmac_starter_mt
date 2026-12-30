"""Team time: this month so far by default, never a day to come; no figure
where nobody says the working hours."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

from dotmac_kernel.waiting import MyTeam
from dotmac_projects import team_time


def test_the_period_and_the_share() -> None:
    today = date(2027, 3, 10)
    assert team_time.period("", today) == (date(2027, 3, 1), today)
    assert team_time.period("2027-02-01..2027-12-31", today)[1] == today
    assert team_time.period("nonsense", today) == (date(2027, 3, 1), today)
    assert team_time.share(Decimal(3), Decimal(8)) == "38%"
    assert team_time.share(Decimal(3), Decimal(0)) == "-"
    assert team_time.share(Decimal(3), None) == "-"


def test_it_is_no_ranking() -> None:
    assert [c.key for c in team_time.CATALOGUE.columns if c.sortable] == ["name"]


def test_only_the_people_led_are_read(monkeypatch) -> None:
    said = MyTeam(people=frozenset({uuid4()}), led=frozenset())
    monkeypatch.setattr(team_time, "my_team", lambda ctx: said)
    assert team_time.TeamTimeReader()._all(None, None) == []  # type: ignore[arg-type]


def test_a_period_is_at_most_a_year() -> None:
    today = date(2027, 3, 10)
    first, last = team_time.period("0001-01-01..", today)
    assert (last, (last - first).days) == (today, 365)
    assert team_time.period("0001-01-01..0001-01-02", today)[1] == date(1, 1, 2)
