"""Job descriptions say yes to the text shown; competencies are held or not."""

from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_people import competencies, own_details
from dotmac_people.records import PersonCompetency

_TODAY = date(2026, 3, 3)


def _row(ends_on: date | None = None, ended_on: date | None = None) -> Any:
    return SimpleNamespace(ends_on=ends_on, ended_on=ended_on)


@pytest.mark.parametrize(
    ("rows", "words"),
    [
        ([], "not recorded"),
        ([_row()], "held"),
        ([_row(ends_on=date(2026, 3, 3))], "held until 2026-03-03"),
        ([_row(ends_on=date(2026, 3, 2))], "ended"),
        ([_row(ended_on=date(2026, 1, 1))], "ended"),
        ([_row(ends_on=date(2026, 1, 1)), _row()], "held"),
    ],
)
def test_held_or_not_in_words(rows: list[Any], words: str) -> None:
    assert competencies.said(rows, _TODAY) == words


def test_no_level_or_score_is_kept_about_a_person() -> None:
    names = set(PersonCompetency.__table__.c.keys())
    assert not names & {"level", "score", "rating", "proficiency"}


def test_the_yes_is_for_the_text_shown() -> None:
    do = next(d for d in own_details.OWN_DO if d.code == "description_read")
    assert do.shows is own_details._description_shown
    first = SimpleNamespace(id="a", edition="1", body="Lead the team.")
    later = SimpleNamespace(id="a", edition="1", body="Lead two teams.")
    version = own_details._description_version
    assert version(first) != version(later)
