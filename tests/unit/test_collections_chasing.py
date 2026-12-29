"""Chasing: which step falls on which day, the warning before the stop, and that
nothing is on at the start. Written new; not run."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from dotmac_collections import chasing, settings
from dotmac_collections.arrangement_screens import parse_parts
from dotmac_collections.chasing_models import ReachedStep
from dotmac_collections.chasing_screens import module_with_chasing
from dotmac_collections.chasing_texts import TEXTS
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.work_calendar import WorkCalendar

DUE = date(2027, 1, 13)  # a Wednesday


def _calendar(*days_off: date) -> WorkCalendar:
    return WorkCalendar(
        code="test",
        zone=ZoneInfo("UTC"),
        working_weekdays=frozenset(range(5)),
        day_start=540,
        day_end=1020,
        days_off=frozenset(days_off),
    )


def _plan(**said: object) -> chasing.Plan:
    values: dict[str, object] = {
        "on": True,
        "days_before": (7, 1),
        "on_due_day": True,
        "days_after": (1,),
        "warning_days": 5,
        "stop": True,
        "stop_working_days_only": True,
        "stop_when_not_reached": False,
        "stop_waits_days": 2,
        "slip_waits_days": 3,
    }
    values.update(said)
    return chasing.Plan(**values)  # type: ignore[arg-type]


def test_everything_is_off_at_the_start() -> None:
    assert settings.ON.default is False
    assert settings.STOP_ON.default is False
    assert settings.STOP_WHEN_NOT_REACHED.default is False


def test_reminder_days_are_read_or_there_is_no_step() -> None:
    assert chasing.parse_days("1, 7") == (7, 1)
    assert chasing.parse_days("") == ()
    assert chasing.parse_days("7,soon") == ()


def test_each_reminder_falls_on_its_day() -> None:
    plan, calendar = _plan(), _calendar()
    assert (
        chasing.reminder_today(plan, calendar, DUE, DUE - timedelta(days=7))
        == ReachedStep.DUE_SOON
    )
    assert chasing.reminder_today(plan, calendar, DUE, DUE) == ReachedStep.DUE_TODAY
    assert (
        chasing.reminder_today(plan, calendar, DUE, DUE + timedelta(days=1))
        == ReachedStep.OVERDUE
    )
    assert chasing.reminder_today(plan, calendar, DUE, DUE - timedelta(days=3)) is None


def test_a_day_off_moves_an_early_reminder_back_and_a_late_one_on() -> None:
    plan = _plan()
    assert (
        chasing.reminder_today(plan, _calendar(DUE), DUE, DUE + timedelta(days=1))
        == ReachedStep.OVERDUE
    )
    before = DUE - timedelta(days=1)
    assert (
        chasing.reminder_today(plan, _calendar(before), DUE, before - timedelta(days=1))
        == ReachedStep.DUE_SOON
    )


def test_no_stop_before_a_warning_and_the_time_after_it_is_kept() -> None:
    plan = _plan()
    assert chasing.stop_day(plan, DUE, 7, None) is None
    assert chasing.stop_day(plan, DUE, 7, DUE + timedelta(days=5)) == DUE + timedelta(7)
    late = DUE + timedelta(days=40)
    assert chasing.stop_day(plan, DUE, 7, late) == late + timedelta(days=2)


def test_the_stop_follows_the_days_of_grace_of_the_terms() -> None:
    plan = _plan()
    warned = DUE + timedelta(days=5)
    assert chasing.stop_day(plan, DUE, 14, warned) == DUE + timedelta(days=14)


@pytest.mark.parametrize(
    ("grace", "offsets"), [(7, (5, 7)), (5, (4, 5)), (1, (0, 1)), (0, (0, 1))]
)
def test_a_warning_always_comes_a_day_before_the_stop(
    grace: int, offsets: tuple[int, int]
) -> None:
    assert chasing.stop_offsets(_plan(), grace) == offsets


def test_terms_without_days_of_grace_make_no_stop_by_themselves() -> None:
    assert chasing.stop_offsets(_plan(), None) is None


def test_no_stop_switched_on_means_no_warning_of_one() -> None:
    plan = _plan(stop=False, warning_days=None)
    assert chasing.stop_day(plan, DUE, 7, DUE) is None
    assert not chasing.warning_is_due(plan, DUE, 7, DUE + timedelta(days=90))


def test_a_stop_waits_at_most_two_days_for_a_payment_under_way() -> None:
    assert settings.STOP_WAITS_DAYS.default == 2
    assert settings.STOP_WAITS_DAYS.max_value == 2


def test_every_message_has_a_starting_text_with_amount_number_and_how_to_pay() -> None:
    assert {text.code for text in TEXTS} == {
        f"collections.{step}" for step in ReachedStep if step != ReachedStep.NONE
    }
    for text in TEXTS:
        # one message names everything owed, each with its amount, and the total
        assert {"invoices", "total", "how_to_pay"} <= text.fields


def test_parts_are_read_one_on_each_line_or_refused() -> None:
    assert parse_parts("2027-02-01 100.50\n\n2027-03-01 100") == (
        (date(2027, 2, 1), Decimal("100.50")),
        (date(2027, 3, 1), Decimal("100")),
    )
    for written in ("", "2027-02-01", "soon 100", "2027-02-01 much"):
        with pytest.raises(ActionRefused):
            parse_parts(written)


def test_nobody_holds_a_chasing_right_at_the_start() -> None:
    mine = (
        "collections.chasing",
        "collections.dispute",
        "collections.arrangement",
        "collections.settings",
    )
    held = [
        right
        for right in module_with_chasing.permissions
        if right.code.startswith(mine)
    ]
    assert held
    for right in held:
        assert set(right.default_roles) <= {right.code}
