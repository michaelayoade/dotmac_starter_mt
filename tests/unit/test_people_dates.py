"""Staff dates: days are settings, and nobody else learns a year. Not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import DatasetQuery, Viewer
from dotmac_people import coming_up, staff_dates
from dotmac_people.manifest import module


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(staff_dates, "company_day", lambda db, tenant, at: at.date())


def test_the_days_are_read_as_written_and_empty_is_never() -> None:
    assert staff_dates.days_said("14, 7,0") == (14, 7, 0)
    assert staff_dates.days_said("") == ()


def test_no_message_to_others_says_a_year_or_an_age() -> None:
    for notice in staff_dates.NOTICES:
        if notice.audiences != ("person",):
            assert not {"years", "age", "year"} & set(notice.variables)


def test_the_next_day_of_a_yearly_date() -> None:
    assert coming_up._next(3, 3, date(2030, 3, 1)) == date(2030, 3, 3)
    assert coming_up._next(2, 29, date(2030, 2, 20)) == date(2030, 2, 28)
    assert coming_up._next(6, 1, date(2030, 3, 1)) is None


def test_a_greeting_reaches_the_person_only_on_the_day(monkeypatch) -> None:
    told: list[dict] = []
    monkeypatch.setattr(
        staff_dates, "raise_notice", lambda *a, **k: told.append(k["audiences"])
    )
    now = datetime(2026, 3, 3, tzinfo=UTC)
    say = staff_dates._Telling(None, uuid4(), now)
    say._hr = []
    employee = SimpleNamespace(id=uuid4(), party_id=uuid4(), employee_name="A")
    say.tell(staff_dates.OWN_ANNIVERSARY, employee, "k", date(2026, 3, 4), years="2")
    assert told == []
    say.tell(staff_dates.OWN_ANNIVERSARY, employee, "k", date(2026, 3, 3), years="2")
    assert told == [{"person": [employee.party_id]}]


def test_no_day_is_skipped_however_long_the_job_was_off(monkeypatch) -> None:
    run = SimpleNamespace(done_on=date(2026, 3, 1))
    done: list[date] = []
    monkeypatch.setattr(
        staff_dates, "_tell_day", lambda db, tenant, day, say: done.append(day)
    )
    db = SimpleNamespace(scalar=lambda query: run, flush=lambda: None)
    now = datetime(2026, 3, 9, tzinfo=UTC)
    staff_dates.tell_dates(db, uuid4(), now)
    assert done == [date(2026, 3, n) for n in range(2, 10)]
    done.clear()
    staff_dates.tell_dates(db, uuid4(), now)
    assert done == [date(2026, 3, 9)] and run.done_on == date(2026, 3, 9)


def test_a_greeting_later_than_the_company_allows_is_written_down(monkeypatch) -> None:
    written: list[dict] = []
    sent: list[str] = []
    monkeypatch.setattr(staff_dates, "resolve", lambda *a, **k: 1)
    monkeypatch.setattr(staff_dates.work, "_record", lambda *a, **k: written.append(k))
    monkeypatch.setattr(
        staff_dates, "raise_notice", lambda db, tenant, code, **k: sent.append(code)
    )
    monkeypatch.setattr(staff_dates, "_hr", lambda *a: [])
    person = SimpleNamespace(id=uuid4(), party_id=uuid4(), employee_name="Ada Obi")
    say = staff_dates._Telling(None, uuid4(), datetime(2026, 3, 9, tzinfo=UTC))
    say.on = date(2026, 3, 7)
    say.tell(staff_dates.WELCOME, person, "k", say.on)
    assert not sent and written[0]["day"] == "2026-03-07"
    say.on = date(2026, 3, 8)
    say.tell(staff_dates.WELCOME, person, "k", say.on)
    assert sent == ["people.welcome"]


def test_an_ending_is_told_once_for_the_matter_however_long_away(monkeypatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(
        staff_dates, "raise_notice", lambda db, tenant, code, **k: sent.append(k["key"])
    )
    monkeypatch.setattr(staff_dates, "_hr", lambda *a: [uuid4()])
    monkeypatch.setattr(staff_dates.work, "manager_to_ask", lambda *a: None)
    person = SimpleNamespace(id=uuid4(), party_id=uuid4(), employee_name="Ada Obi")
    say = staff_dates._Telling(None, uuid4(), datetime(2026, 3, 20, tzinfo=UTC))
    for before in (14, 7, 0):
        day = date(2026, 3, 18)
        say.on = day - timedelta(days=before)
        say.tell(staff_dates.PROBATION, person, f"{day}:{before}", day)
    assert not sent
    say.send_held()
    assert sent == [f"people.probation_ending:{person.id}:2026-03-18:0"]


def test_coming_up_is_asked_by_keys_with_its_two_values_and_its_right() -> None:
    """D-1846: it reads birth dates, which no field of the list declares."""
    data = next(d for d in module.datasets if d.code == "people.employee")
    (said,) = (f for f in data.filters if f.name == "coming_up")
    assert said.values == ("week", "month") and said.reads == ()
    assert data.filter_rights("coming_up") == (coming_up.READ,)
    assert data.filter_audited("coming_up")
    viewer = Viewer(uuid4(), lambda right: True, "staff")
    for value in said.values:
        query = DatasetQuery(viewer, ("id",), {"coming_up": value}, None, 1)
        reader: Any = data.reader
        found = reader.filtered_query(TenantScope(uuid4()), query).compile()
        assert "dates_quiet" in str(found)
    with pytest.raises(ValueError):
        coming_up.FILTER.ids(TenantScope(uuid4()), "year")  # type: ignore[misc]
