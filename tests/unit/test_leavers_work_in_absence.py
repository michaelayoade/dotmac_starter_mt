"""Leave or a suspension says what falls in it (W4)."""

from __future__ import annotations

import inspect

from dotmac_people import falls
from dotmac_people.leaving import AWAY_WORK
from dotmac_people.manifest import module
from dotmac_ticketing import people_care_link as care_ticketing
from dotmac_work_orders import people_care_link as care_work_orders


def test_visits_and_tickets_are_counted_for_an_absence() -> None:
    for bridge, sort in ((care_work_orders, "visit"), (care_ticketing, "ticket")):
        given = [c.entry for c in bridge.module.contributions if c.point == AWAY_WORK]
        assert [one.code for one in given] == [sort]


def test_the_planner_message_is_declared() -> None:
    assert falls.FALLS in [c.entry for c in module.contributions]


def test_a_visit_is_whose_installer_the_planning_filled() -> None:
    for road in (
        care_work_orders._items,
        care_work_orders._in_days,
        care_work_orders._give,
    ):
        assert "installer_id" in inspect.getsource(road)
        assert "current_assignee" not in inspect.getsource(road)


def test_the_planner_is_not_told_who_is_suspended() -> None:
    assert "lifted" not in inspect.getsource(falls.tell_planner)
