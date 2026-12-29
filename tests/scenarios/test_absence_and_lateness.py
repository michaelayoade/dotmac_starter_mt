"""The daily job proposes an absence for a day with nothing noted, somebody
confirms it and the day stands as absent; a person asks to come late today and
it is approved. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import planning, work
from dotmac_people import settings as people_settings
from dotmac_people.records import AbsenceProposal, AttendanceCorrection, AttendanceDay
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E62")
def test_an_absence_is_proposed_and_lateness_is_asked(cast: Cast) -> None:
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
        upsert_by_key(
            ctx.db,
            people_settings.DOMAIN,
            people_settings.PROPOSE_ABSENCES.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("hr", HR) as ctx:
        missed = work.working_days(
            ctx.db, ctx.tenant_id, today - timedelta(days=14), today - timedelta(days=1)
        )[-1]
        on = missed + timedelta(days=1)
        assert planning.propose_absences(ctx.db, tenant_id=ctx.tenant_id, on=on) >= 1
        assert planning.propose_absences(ctx.db, tenant_id=ctx.tenant_id, on=on) == 0
    decider = HR | {
        "people.absence_proposal.read",
        "people.absence_proposal.decide",
    }
    with cast.staff("hr", decider) as ctx:
        proposed = ctx.db.scalars(
            select(AbsenceProposal.id).where(
                AbsenceProposal.employee_id
                == work.staff_of(ctx.db, ctx.tenant_id, worker).id
            )
        ).one()
        carry_out(ctx, AbsenceProposal, "confirm", proposed, key=f"{key}:confirm")
    with cast.staff("hr", HR) as ctx:
        days = {d.on_day: d for d in ctx.db.scalars(select(AttendanceDay))}
        assert days[missed].status == "absent", "the confirmed day is not noted"
    with cast.staff("hr", decider) as ctx:
        carry_out(
            ctx,
            AbsenceProposal,
            "take_back",
            proposed,
            key=f"{key}:take-back",
            reason="They were at work.",
        )
    with cast.staff("hr", HR) as ctx:
        assert missed not in {d.on_day for d in ctx.db.scalars(select(AttendanceDay))}
        assert ctx.db.get(AbsenceProposal, proposed).status == "proposed"
    with cast.staff("hr", decider) as ctx:
        carry_out(ctx, AbsenceProposal, "confirm", proposed, key=f"{key}:confirm-again")

    with cast.staff("second worker", frozenset()) as ctx:
        work.ask_late_early(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=worker,
            ask="late",
            on=today,
            explanation="The bus",
        )
        asked = ctx.db.scalars(select(AttendanceCorrection.id)).one()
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
