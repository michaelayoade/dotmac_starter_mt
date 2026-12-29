"""Staff numbers for a return: numbers only, the unknown named so. Written new,
not run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import Partner
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_people import headcount, party_people


def _count(monkeypatch, staff, genders=(), home="NG"):
    monkeypatch.setattr(headcount, "company_country", lambda *a: home)
    monkeypatch.setattr(headcount, "groups", lambda *a: ("Technical",))
    monkeypatch.setattr(headcount, "_genders", lambda *a: dict(genders))
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: staff))
    return headcount.count(db, uuid4(), lambda right: True, date(2026, 12, 31))


def test_what_is_not_recorded_is_counted_as_such(monkeypatch) -> None:
    one, two, three = uuid4(), uuid4(), uuid4()
    staff = [(one, "Technical", "NG"), (two, "Old group", None), (three, None, "GH")]

    assert _count(monkeypatch, staff, [(one, "female"), (two, "not_known")]) == [
        ("Technical / of the company's country / female", 1),
        ("not recorded / not recorded / not recorded", 1),
        ("not recorded / other / not recorded", 1),
    ]


def test_no_company_country_is_refused_not_guessed(monkeypatch) -> None:
    with pytest.raises(QueryRefused, match="country"):
        _count(monkeypatch, [], home="")


def test_no_line_names_a_person() -> None:
    assert not headcount.MEASURE.person and not headcount.MEASURE.team
    assert {column.name for column in headcount.DATA.columns} == {
        "id",
        "at",
        "record_kind",
        "record",
        "part",
        "number",
    }


def _giver(monkeypatch) -> list:
    """Party's own giver, composed; only the read of its table is kept empty."""
    (given,) = [
        c
        for c in party_people.module.contributions
        if c.point == headcount.GENDER_POINT
    ]
    assert isinstance(given.entry, Partner)
    monkeypatch.setattr(headcount, "active_contributions", lambda p: [given.entry])
    asked: list = []
    db = SimpleNamespace(
        execute=lambda query: asked.append(query) or SimpleNamespace(all=list)
    )
    return [db, asked]


@pytest.mark.parametrize(
    "rights", [(), ("party.identity.read",), ("party.identity.show",)]
)
def test_gender_is_counted_only_with_the_counting_right(monkeypatch, rights) -> None:
    db, asked = _giver(monkeypatch)
    with pytest.raises(QueryRefused, match="identity details"):
        headcount._genders(db, uuid4(), set(rights).__contains__, [uuid4()])
    assert not asked


def test_the_counting_right_counts(monkeypatch) -> None:
    db, asked = _giver(monkeypatch)
    holds = {"party.identity.count"}.__contains__
    assert headcount._genders(db, uuid4(), holds, [uuid4()]) == {}
    assert len(asked) == 1
