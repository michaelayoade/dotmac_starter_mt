"""E68: whole days on the planning page, and the pages a list links to."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from dotmac_kernel.page_types import planning_of
from dotmac_people.leave_plan import LEAVE_PLAN, SURFACE
from dotmac_staff_workspace.planning_pages import covered

_ZONE = ZoneInfo("Africa/Lagos")
_DAYS = [date(2027, 1, 4) + timedelta(days=n) for n in range(7)]


def test_leave_lies_on_every_day_it_covers_that_is_shown() -> None:
    record = {"from_day": date(2027, 1, 2), "until_day": date(2027, 1, 5)}
    assert covered(record, LEAVE_PLAN, _ZONE, _DAYS) == _DAYS[:2]
    assert covered({"from_day": None}, LEAVE_PLAN, _ZONE, _DAYS) == []


def test_what_has_a_time_lies_on_the_day_it_starts() -> None:
    record = {
        "from_day": datetime(2027, 1, 4, 9, tzinfo=UTC),
        "until_day": datetime(2027, 1, 6, 9, tzinfo=UTC),
    }
    assert covered(record, LEAVE_PLAN, _ZONE, _DAYS) == _DAYS[:1]


def test_the_leave_list_links_to_its_own_page() -> None:
    manifest = SimpleNamespace(code="people", web_surfaces=(SURFACE,))
    found = planning_of([manifest], "people.leave_request")
    assert found == [("people", LEAVE_PLAN)]
    assert planning_of([manifest], "people.employee") == []


def test_a_card_says_nothing_of_why_or_what_kind() -> None:
    assert LEAVE_PLAN.shown == ("status",)
