"""Somebody who left is taken on again from a later day: they stay as they were
until the module's job on that day. Another return is ordered and taken back.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.records import EmploymentPeriod
from sqlalchemy import select

from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast

RIGHTS = frozenset(
    {"people.employee.read", "people.employee.change", "people.employee.end"}
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _staff(cast: Cast, held: Held):  # type: ignore[no-untyped-def]
    with cast.staff("hr", RIGHTS) as ctx:
        return ctx.db.get(
            kind("employee").model,
            UUID(held.ids["employee"]),
            populate_existing=True,
        )


def test_a_return_takes_effect_on_its_day(cast: Cast) -> None:
    held = Held()
    key = f"back:{held.run}"
    worker = cast.person("second worker")
    with cast.staff("hr", RIGHTS) as ctx:
        today = ctx.now.date()
        now = ctx.now
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={"person": str(worker), "joined_on": today.isoformat()},
        )
    with cast.staff("hr", RIGHTS) as ctx:
        ending = {"last_day": today.isoformat(), "how": "resigned", "why": "Agreed"}
        ending["close_now"] = "true"
        act(
            ctx,
            held,
            f"{key}:end",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )

    def order(name: str, days: int) -> None:
        with cast.staff("hr", RIGHTS) as ctx:
            act(
                ctx,
                held,
                f"{key}:{name}",
                "employee",
                "employee",
                "rehire",
                values={"back_on": (today + timedelta(days=days)).isoformat()},
            )

    order("first", 10)
    back = today + timedelta(days=10)
    with refused_saying(f"They come back on {back}. Take that back first."):
        order("twice", 12)
    with cast.staff("hr", RIGHTS) as ctx:
        act(ctx, held, f"{key}:back", "employee", "employee", "take_back_return")
    assert _staff(cast, held).returns_on is None

    order("again", 10)
    cast.run_job("people", "people_leavers")
    before = _staff(cast, held)
    assert before.status == EmployeeStatus.RESIGNED, "back before the day"
    assert before.returns_on == today + timedelta(days=10)
    assert before.date_of_leaving == today

    cast.run_job("people", "people_leavers", at=now + timedelta(days=10))
    after = _staff(cast, held)
    assert after.status == EmployeeStatus.ACTIVE
    assert after.date_of_joining == today + timedelta(days=10)
    assert after.returns_on is None and after.date_of_leaving is None


def _leaving(cast: Cast, name: str, days: int) -> tuple[Held, str, date]:
    """Hired today and ended by HR, the last day ``days`` from now."""
    held = Held()
    key = f"{name}:{held.run}"
    worker = cast.person("second worker")
    with cast.staff("hr", RIGHTS) as ctx:
        today = ctx.now.date()
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={"person": str(worker), "joined_on": today.isoformat()},
        )
    with cast.staff("hr", RIGHTS) as ctx:
        ending = {"how": "resigned", "why": "Agreed"}
        ending["last_day"] = (today + timedelta(days=days)).isoformat()
        act(
            ctx,
            held,
            f"{key}:end",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )
    return held, key, today


def _again(
    cast: Cast, held: Held, key: str, who: str, rights: frozenset[str], back: date
) -> None:
    with cast.staff(who, rights) as ctx:
        act(
            ctx,
            held,
            f"{key}:{who}:{back}",
            "employee",
            "employee",
            "rehire",
            values={"back_on": back.isoformat()},
        )


def test_nobody_takes_themselves_on_again(cast: Cast) -> None:
    # D-1255: they still sign in until their last day
    held, key, today = _leaving(cast, "own", 5)
    with refused_saying("Somebody else takes you on again."):
        _again(cast, held, key, "second worker", RIGHTS, today + timedelta(days=6))
    assert _staff(cast, held).returns_on is None


def test_with_no_day_between_the_right_to_end_is_asked(cast: Cast) -> None:
    # D-1256
    held, key, today = _leaving(cast, "open", 5)
    officer = RIGHTS - {"people.employee.end"}
    with refused_saying("who may end an employment takes them on again."):
        _again(cast, held, key, "officer", officer, today + timedelta(days=6))
    assert _staff(cast, held).returns_on is None
    _again(cast, held, key, "hr", RIGHTS, today + timedelta(days=6))
    assert _staff(cast, held).returns_on == today + timedelta(days=6)
    with cast.staff("officer", officer) as ctx:
        act(ctx, held, f"{key}:undo", "employee", "employee", "take_back_return")
    # a day between: everything is closed first, so the officer may
    _again(cast, held, key, "officer", officer, today + timedelta(days=7))


def test_a_suspension_ends_with_the_employment(cast: Cast) -> None:
    # D-1257
    name = "stood-down"
    held = Held()
    key = f"{name}:{held.run}"
    worker = cast.person("second worker")
    with cast.staff("hr", RIGHTS) as ctx:
        today = ctx.now.date()
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={"person": str(worker), "joined_on": today.isoformat()},
        )
    rights = RIGHTS | {"people.suspension.read", "people.suspension.change"}
    with cast.staff("hr", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:suspension",
            "suspension",
            "suspension",
            given={
                "employee_id": held.ids["employee"],
                "from_day": today.isoformat(),
                "until_day": "",
                "explanation": "Made up",
            },
        )
    with cast.staff("hr", RIGHTS) as ctx:
        ending = {"last_day": today.isoformat(), "how": "resigned", "why": "Agreed"}
        ending["close_now"] = "true"
        act(
            ctx,
            held,
            f"{key}:end",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )
    with cast.staff("hr", rights) as ctx:
        row = ctx.db.get(
            kind("suspension").model,
            UUID(held.ids["suspension"]),
            populate_existing=True,
        )
        assert row.until_day == today and row.hold_id is None
        assert row.lifted_on is not None and not row.never_held


def test_closed_late_a_later_suspension_keeps_its_hold(cast: Cast) -> None:
    # D-1274
    held = Held()
    key = f"late:{held.run}"
    worker = cast.person("second worker")
    with cast.staff("hr", RIGHTS) as ctx:
        today = ctx.now.date()
        joined = (today - timedelta(days=10)).isoformat()
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={"person": str(worker), "joined_on": joined},
        )
    with cast.staff("hr", RIGHTS) as ctx:
        ending = {"last_day": today.isoformat(), "how": "resigned", "why": "Agreed"}
        act(
            ctx,
            held,
            f"{key}:end",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )
    # five days pass without the job: the old employment is still to be closed
    last = today - timedelta(days=5)
    with cast.staff("hr", RIGHTS) as ctx:
        period = ctx.db.scalars(
            select(EmploymentPeriod).where(
                EmploymentPeriod.employee_id == UUID(held.ids["employee"])
            )
        ).one()
        assert period.closed_at is None
        employee = ctx.db.get(kind("employee").model, UUID(held.ids["employee"]))
        period.ended_on = employee.date_of_leaving = last
    _again(cast, held, key, "hr", RIGHTS, today)
    rights = RIGHTS | {"people.suspension.read", "people.suspension.change"}
    with cast.staff("hr", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:suspension",
            "suspension",
            "suspension",
            given={
                "employee_id": held.ids["employee"],
                "from_day": today.isoformat(),
                "until_day": "",
                "explanation": "Made up",
            },
        )

    cast.run_job("people", "people_leavers")

    with cast.staff("hr", rights) as ctx:
        row = ctx.db.get(
            kind("suspension").model,
            UUID(held.ids["suspension"]),
            populate_existing=True,
        )
        assert row.hold_id is not None and row.lifted_on is None
        assert row.until_day is None and not row.never_held
