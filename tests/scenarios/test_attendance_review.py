"""A person checks in and out, asks to have a missed day put right, and somebody
else decides it: the day then stands as present. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import work
from dotmac_people.records import AttendanceCorrection, AttendanceDay
from sqlalchemy import select

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E62")
def test_a_missed_day_is_put_right(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    worker = cast.person("second worker")
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, worker),
                "use_them": "on",
                "joined_on": (today - timedelta(days=60)).isoformat(),
            },
        )

    with cast.staff("second worker", frozenset()) as ctx:
        for leaving in (False, True):
            work.check(ctx.db, tenant_id=ctx.tenant_id, actor=worker, leaving=leaving)
        with pytest.raises(work.Refused):
            work.check(ctx.db, tenant_id=ctx.tenant_id, actor=worker, leaving=False)
        missed = work.working_days(
            ctx.db, ctx.tenant_id, today - timedelta(days=14), today - timedelta(days=1)
        )[-1]
        work.ask_correction(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=worker,
            first=missed,
            last=missed,
            explanation="The door did not register me",
        )
        asked = ctx.db.scalars(select(AttendanceCorrection.id)).one()
        with pytest.raises(work.Refused):
            work.decide_correction(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=worker,
                correction_id=asked,
                approve=True,
                any_of=True,
                manager=False,
            )

    with cast.staff("hr", HR) as ctx:
        work.decide_correction(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=cast.person("the one person"),
            correction_id=asked,
            approve=True,
            any_of=True,
            manager=False,
        )
    with cast.staff("hr", HR) as ctx:
        assert ctx.db.get(AttendanceCorrection, asked).status == "approved"
        days = {d.on_day: d for d in ctx.db.scalars(select(AttendanceDay))}
        assert days[missed].status == "present", "the day is still missing"
        assert days[missed].noted == "correction"
        assert days[today].came_at and days[today].left_at, "today is half noted"
