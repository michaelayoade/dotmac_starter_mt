"""The company sets its working days and a holiday on the calendar page, and work
is counted by them; an event is put in the calendar and answered; anniversary and
birthday are greeted, and probation and contract ends are told. The birthday and
the probation date are planted (typed on the staff record, E47). Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.list_action import run_action
from dotmac_kernel.record_kinds import CALENDAR_CHANGE
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.work_calendar import calendar_for
from dotmac_party.models import PartyIdentity
from dotmac_people.events import CALENDAR_EVENTS, REMINDER, remind
from dotmac_people.records import Employee, EventInvitation
from dotmac_people.staff_dates import (
    BIRTHDAY,
    CONTRACT,
    OWN_ANNIVERSARY,
    PROBATION,
    tell_dates,
)
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, reached_at


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E55")
def test_a_holiday_is_not_a_working_day(cast: Cast) -> None:
    monday = date(2026, 12, 28)
    held = Held()
    key = f"walk:{held.run}"
    # the calendar page's own actions: a new calendar, then a day off
    with cast.staff("administrator", frozenset({CALENDAR_CHANGE})) as ctx:
        run_action(
            ctx,
            kind("company_calendar").kind.declared.spec,
            "new",
            "",
            {
                "short_code": "office",
                "calendar_name": "Office",
                **{f"day_{n}": "true" if n < 5 else "false" for n in range(7)},
                "opens_at": "08:00",
                "closes_at": "17:00",
                "count_off": "true",
                "make_default": "true",
            },
            None,
            key=f"{key}:calendar",
        )
    with cast.staff("administrator", frozenset({CALENDAR_CHANGE})) as ctx:
        run_action(
            ctx,
            kind("company_day_off").kind.declared.spec,
            "add",
            "",
            {"on_day": monday.isoformat(), "off_name": "Made-up holiday"},
            None,
            key=f"{key}:off",
        )
    with cast.staff("administrator", frozenset({CALENDAR_CHANGE})) as ctx:
        found = calendar_for(ctx.db, ctx.tenant_id, "office")
        assert not found.is_working(monday)
        assert found.move(monday, "after") == date(2026, 12, 29)


PLANNER = frozenset(
    {
        "people.employee.read",
        "people.employee.change",
        "people.company_event.read",
        "people.company_event.change",
        "people.event_invitation.read",
    }
)


@pytest.mark.journey("E55", "E77")
def test_an_event_is_answered_and_a_year_of_service_greeted(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = cast.person("second worker")
    today = datetime.now(UTC).date()
    soon = today + timedelta(days=10)
    # joined this day some years ago: four back finds a 29th of February again
    joined = today.replace(year=today.year - 4)
    with cast.staff("hr", PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, worker),
                "use_them": "on",
                "joined_on": joined.isoformat(),
            },
        )
    with cast.staff("hr", PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:event",
            "event",
            "company_event",
            given={"title": f"Made-up party {held.run[:8]}", "on_day": str(soon)},
        )
    with cast.staff("hr", PLANNER) as ctx:
        act(
            ctx,
            held,
            f"{key}:invite",
            "event",
            "company_event",
            "invite_person",
            values={"invitee": held.ids["employee"]},
        )
    with cast.staff("hr", PLANNER) as ctx:
        invitation = ctx.db.scalars(
            select(EventInvitation.id).where(EventInvitation.tenant_id == ctx.tenant_id)
        ).one()
    # nobody answers for another
    # the module's refusal
    with (
        pytest.raises(ConflictError, match=r"Only the person invited answers\."),
        cast.staff("hr", PLANNER | {"people.event_invitation.answer"}) as ctx,
    ):
        carry_out(ctx, EventInvitation, "say_no", invitation, key=f"{key}:theirs")
    with cast.outside("own", worker) as ctx:
        carry_out(ctx, EventInvitation, "say_yes", invitation, key=f"{key}:yes")
    with cast.staff("hr", PLANNER) as ctx:
        row = ctx.db.get(EventInvitation, invitation)
        assert str(row.status) == "yes", row.status
        shown = CALENDAR_EVENTS.target.days(ctx.db, ctx.tenant_id, soon, soon)
        assert shown == [(soon, f"Made-up party {held.run[:8]}")], shown

    # the day before, who is coming is reminded
    with cast.staff("job", frozenset()) as ctx:
        remind(ctx.db, ctx.tenant_id, ctx.now + timedelta(days=9))
    with cast.staff("hr", PLANNER) as ctx:
        reminded = ctx.db.scalars(
            select(NoticeMessage.party_id).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == REMINDER.code,
            )
        ).all()
        assert worker in reminded, "no reminder the day before"

    with cast.staff("job", frozenset()) as ctx:
        tell_dates(ctx.db, ctx.tenant_id, ctx.now)
    with cast.staff("hr", PLANNER) as ctx:
        greeted = ctx.db.scalars(
            select(NoticeMessage.party_id).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == OWN_ANNIVERSARY.code,
            )
        ).all()
        assert worker in greeted, "no greeting on the anniversary"

    # a birthday, planted: the identity page is the staff record's journey
    other = cast.person("third worker")
    with cast.staff("hr", PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:other",
            "other",
            "employee",
            given={
                "contact": reached_at(ctx, other),
                "use_them": "on",
                "joined_on": today.isoformat(),
            },
        )
        ctx.db.add(
            PartyIdentity(
                tenant_id=ctx.tenant_id,
                party_id=other,
                date_of_birth=(today + timedelta(days=1)).replace(year=2000),
            )
        )
    # what probation and a contract are due by; typed on the staff record (E47)
    with cast.staff("hr", PLANNER | {"people.contract.change"}) as ctx:
        tomorrow = today + timedelta(days=1)
        ctx.db.get(Employee, UUID(held.ids["other"])).probation_end_date = tomorrow
        make(
            ctx,
            held,
            f"{key}:contract",
            "contract",
            "employment_contract",
            given={
                "employee_id": held.ids["other"],
                "reference": f"K{held.run[:6]}",
                "starts_on": today.isoformat(),
                "ends_on": (tomorrow + timedelta(days=7)).isoformat(),
            },
        )
    with cast.staff("job", frozenset()) as ctx:
        # the day is marked done: run it again as of tomorrow
        tell_dates(ctx.db, ctx.tenant_id, ctx.now + timedelta(days=1))
    with cast.staff("hr", PLANNER) as ctx:
        told = set(
            ctx.db.scalars(
                select(NoticeMessage.notice_code).where(
                    NoticeMessage.tenant_id == ctx.tenant_id
                )
            )
        )
        for notice in (BIRTHDAY, PROBATION, CONTRACT):
            assert notice.code in told, notice.code
