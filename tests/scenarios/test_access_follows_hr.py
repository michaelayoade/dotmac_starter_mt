"""Staff access follows HR: the job's role is proposed on hiring, a person
confirms it, and it closes on the last day.

Written only: it has not been run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import job_roles
from dotmac_people.leaving import signs_in

from tests.scenarios.access import ADMIN
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR
from tests.scenarios.second_step import own_code

RIGHTS = HR | {
    "people.job_title.read",
    "people.job_title.change",
    "people.job_role.read",
    "people.job_role.change",
    "people.employee.end",
    "access_admin.grants.manage",
    "access_admin.users.manage",
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E50")
@pytest.mark.journey("E46")
def test_access_is_proposed_confirmed_and_closed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    person = cast.person("second new starter")
    run = held.run[:8]

    with cast.staff("hr", RIGHTS) as ctx:
        day = ctx.now.date().isoformat()
        make(
            ctx,
            held,
            f"{key}:title",
            "title",
            "job_title",
            given={"code": run, "name": f"Clerk {run}"},
        )
        role = job_roles.role_options(ctx)[0][0]
        make(
            ctx,
            held,
            f"{key}:role",
            "role",
            "job_role",
            given={"designation_id": held.ids["title"], "role_code": role},
        )
    with cast.staff("hr", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": day,
                "as_title": held.ids["title"],
            },
        )
        # proposed only: nothing is given by hiring
        assert not signs_in(ctx.db, ctx.tenant_id, person)
    with cast.staff("hr", RIGHTS) as ctx:
        shown = job_roles.covered(ctx, UUID(held.ids["employee"]))
        assert role in shown["proposed_roles"].split()
    # it asks the presser's own code, which a person with a role has
    code = own_code(cast, ADMIN)
    with cast.acting(*ADMIN) as ctx:
        act(
            ctx,
            held,
            f"{key}:setup",
            "employee",
            "employee",
            "set_up_account",
            values=shown,
            own_code=code,
        )
    with cast.staff("hr", RIGHTS) as ctx:
        assert signs_in(ctx.db, ctx.tenant_id, person)
        act(
            ctx,
            held,
            f"{key}:end",
            "employee",
            "employee",
            "end_employment",
            values={"last_day": day, "how": "resigned", "why": "Moving away"},
        )
    with cast.staff("hr", RIGHTS) as ctx:
        assert not signs_in(ctx.db, ctx.tenant_id, person)
