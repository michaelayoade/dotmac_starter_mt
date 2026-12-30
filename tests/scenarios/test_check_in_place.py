"""Where the company asks, the place a person checks in and out from is noted,
a second check-in of the day is refused, and one from away from the work place
is noted and told to the lead. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import settings as people_settings
from dotmac_people import work
from dotmac_people.records import AttendanceDay
from dotmac_people.work_places import AWAY
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.company import reporting_line
from tests.scenarios.hired_staff import (
    HR_MANAGER,
    HR_OFFICER,
    address_of,
    own_address,
)
from tests.scenarios.journey import Held, act, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.staff_browser import chooses_and_signs_in, mailed_link

_MINE = "/admin/staff-work/me"

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E61")
@pytest.mark.journey("J53")
def test_the_place_of_a_check_in_is_noted(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    lead = reporting_line(
        cast, held, key, ("worker", "staff"), ("team lead", "team_lead")
    )["team lead"]
    employee = held.ids["line:worker:employee"]
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:place",
            "place",
            "work_place",
            given={"name": "Office", "position": "6.500000,3.300000"},
        )
        act(
            ctx,
            held,
            f"{key}:place:set",
            "line:worker:employee",
            "employee",
            "set_work_place",
            values={"at_place": held.ids["place"]},
        )
    with cast.acting(*HR_MANAGER) as ctx:
        for spec, value in (
            (people_settings.ASK_LOCATION, "true"),
            (people_settings.ARRIVAL_DISTANCE, "100"),
        ):
            upsert_by_key(
                ctx.db,
                people_settings.DOMAIN,
                spec.key,
                value,
                tenant_id=ctx.tenant_id,
            )
    far = ("6.510000", "3.300000")  # about a kilometre north of the office
    address = address_of(held, "line worker")
    with mail_server(cast, database) as mail, browsers(cast) as another:
        phone = another()
        chooses_and_signs_in(cast, phone, mailed_link(mail, address), address)
        where = {"latitude": far[0], "longitude": far[1], "accuracy": "10"}
        came = phone.send(phone.open(_MINE), _MINE, action="check_in", **where)
        assert came.status_code == 303, "not checked in"
        again = phone.send(phone.open(_MINE), _MINE, action="check_in", **where)
        assert said(again, "Today is already noted."), "checked in twice"
        # the phone refuses the place: the form goes without one
        left = phone.send(again, _MINE, action="check_out")
        assert left.status_code == 303, "not checked out"
    with cast.acting(*HR_MANAGER) as ctx:
        day = ctx.db.scalars(
            select(AttendanceDay).where(AttendanceDay.employee_id == UUID(employee))
        ).one()
        assert day.came_latitude == Decimal(far[0])
        assert day.came_longitude == Decimal(far[1])
        assert day.came_away_metres and day.came_away_metres > 1000
        assert day.left_at and day.left_latitude is None
        told = ctx.db.scalars(
            select(NoticeMessage.party_id).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == AWAY.code,
            )
        ).all()
        assert told == [lead], "the lead is not told"


def test_a_place_that_is_no_place_is_not_noted(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = reporting_line(
        cast, held, key, ("worker", "staff"), ("team lead", "team_lead")
    )["worker"]
    # asked, so that a place could be noted
    with cast.acting(*HR_MANAGER) as ctx:
        upsert_by_key(
            ctx.db,
            people_settings.DOMAIN,
            people_settings.ASK_LOCATION.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("worker", "staff") as ctx:
        for leaving in (False, True):
            work.check(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=worker,
                leaving=leaving,
                position=("not", "a place"),
            )
    with cast.acting(*HR_MANAGER) as ctx:
        day = ctx.db.scalars(
            select(AttendanceDay).where(
                AttendanceDay.employee_id == UUID(held.ids["line:worker:employee"])
            )
        ).one()
        assert day.left_at and day.came_latitude is None
        assert day.left_latitude is None
