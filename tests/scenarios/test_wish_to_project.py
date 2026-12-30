"""A place that is not served: the wish is kept, approved and carried to a
project by a person.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.models import Project
from dotmac_qualification.models import BuildingRequest
from sqlalchemy import select

from tests.scenarios.journey import Held, Missing, act, carry_out, gap, make
from tests.scenarios.people import Cast

RIGHTS = frozenset(
    {
        "qualification.coverage_area.read",
        "qualification.coverage_area.change",
        "qualification.coverage_check.read",
        "qualification.coverage_check.change",
        "qualification.building_request.read",
        "qualification.building_request.change",
        "qualification.building_request.approve",
        "projects.project.read",
        "projects.project.change",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J50", part=True)
def test_a_wish_to_be_served_becomes_a_project(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    who = f"Made-up asker {held.run[:8]}"
    with cast.staff("planner", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:area",
            "area",
            "coverage_area",
            given={
                "name": f"Made-up fringe {held.run[:6]}",
                "place_id": "",
                "border_points": "20, 20\n20, 21\n21, 21\n21, 20",
                "serviceable": "false",
                "is_active": "true",
            },
        )
    with cast.staff("desk", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:check",
            "check",
            "coverage_check",
            given={"latitude": "20.5", "longitude": "20.5", "technology": ""},
        )
    with cast.staff("desk", RIGHTS) as ctx:
        act(
            ctx,
            held,
            f"{key}:wish",
            "check",
            "coverage_check",
            "ask_to_build",
            values={"who": who, "reach": "wish@example.com"},
        )
    with cast.staff("planner", RIGHTS) as ctx:
        wish = ctx.db.scalars(
            select(BuildingRequest.id).where(
                BuildingRequest.tenant_id == ctx.tenant_id,
                BuildingRequest.asked_by == who,
            )
        ).one()
        held.ids["wish"] = str(wish)
        carry_out(ctx, BuildingRequest, "approve", wish, key=f"{key}:approve")
    with cast.staff("planner", RIGHTS) as ctx:
        act(
            ctx,
            held,
            f"{key}:carry",
            "wish",
            "building_request",
            "carry_to_project",
            values={"project_name": "Build to the fringe"},
        )
    with cast.staff("planner", RIGHTS) as ctx:
        code = f"BR-{UUID(held.ids['wish']).hex[:12].upper()}"
        assert ctx.db.scalar(
            select(Project.id).where(
                Project.tenant_id == ctx.tenant_id, Project.code == code
            )
        ), "no project carries the wish"
    raise Missing(
        "a wish to be served, not fully played:\n"
        + "\n".join(
            (
                gap("qualification", "the check from the open page by a stranger"),
                gap("qualification", "the asker is told when the area is served"),
            )
        )
    )
