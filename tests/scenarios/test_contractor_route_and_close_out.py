"""A contractor's route revision, line as built and close-out: handed in from
their portal, accepted by the planner, and each one kept.

The contractor and their running contract are the walks' kit. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.definitions import JobPaper, Project
from dotmac_projects.settings import CONTRACTORS_SEE

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, sees

PLANNER = ("planner", "planner")
_FIRST = "0.001,0.001;0.002,0.002"
_SECOND = "0.001,0.001;0.003,0.003"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J47")
def test_a_contractors_route_as_built_and_close_out(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = cast.contractor("contractor")
    cast.switch_on(CONTRACTORS_SEE)
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"R{held.run[:6]}",
                "name": "Made-up line",
                "contractor_id": str(contractor),
                "contractor_brief": "Lay the made-up line.",
            },
        )
    project = UUID(held.ids["project"])
    with cast.acting(*PLANNER) as ctx:
        carry_out(ctx, Project, "start", project, key=f"{key}:start")

    def hands_in(step: str, sort: str, line: str) -> UUID:
        with cast.outside("installer", contractor) as ctx:
            values = {"sort": sort, "note": f"Made-up {step}.", "route_path": line}
            return create_own(
                ctx, kind("job_paper"), values, f"{key}:{step}", parent=project
            )

    papers = {
        "route": hands_in("route", "route_revision", _FIRST),
        "changed": hands_in("changed", "route_revision", _SECOND),
        "built": hands_in("built", "as_built", _SECOND),
        "done": hands_in("done", "close_out", ""),
    }
    for step, paper in papers.items():
        with cast.acting(*PLANNER) as ctx:
            carry_out(ctx, JobPaper, "accept", paper, key=f"{key}:accept:{step}")
    with cast.acting(*PLANNER) as ctx:
        carry_out(ctx, Project, "complete", project, key=f"{key}:complete")

    with cast.outside("installer", contractor) as ctx:
        for paper in papers.values():
            sees(ctx, "job_paper", paper)
    with cast.acting(*PLANNER) as ctx:
        kept = {
            name: ctx.db.get(JobPaper, paper, populate_existing=True)
            for name, paper in papers.items()
        }
        assert {str(one.status) for one in kept.values()} == {"accepted"}
        assert kept["route"].route_path == _FIRST, "the first route was overwritten"
        assert kept["changed"].route_path == _SECOND
        assert kept["built"].route_path == _SECOND, "the line as built is not kept"
        assert str(ctx.db.get(Project, project).status) == "completed"
