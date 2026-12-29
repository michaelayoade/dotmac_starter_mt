"""A contractor's project: only their own, no price or customer, papers handed in
and answered, and a replaced contractor loses it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.definitions import JobPaper, Project
from dotmac_projects.records import change_project
from dotmac_projects.settings import CONTRACTORS_SEE

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _seen(ctx: ListContext, code: str, record_id: str) -> Mapping[str, Any] | None:
    data = next(d for d in installed_datasets() if d.code == code)
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    query = DatasetQuery(viewer, ("id",), {}, None, 2, ids=(record_id,), road=Use.LIST)
    return next(
        iter(data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows), None
    )


@pytest.mark.journey("J47")
def test_a_contractor_and_their_project(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    first = cast.contractor("contractor")
    second = cast.contractor("another contractor")
    cast.switch_on(CONTRACTORS_SEE)
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Made-up build",
                "contractor_id": str(first),
                "contractor_brief": "Lay the made-up line.",
            },
        )
    project = held.ids["project"]
    with cast.acting("planner", "planner") as ctx:
        # the papers exist once the project runs
        carry_out(ctx, Project, "start", UUID(project), key=f"{key}:start")
    with cast.outside("installer", second) as ctx:
        assert _seen(ctx, "projects.project", project) is None, "sees another's"
    with cast.outside("installer", first) as ctx:
        assert _seen(ctx, "projects.project", project) is not None
        paper = create_own(
            ctx,
            kind("job_paper"),
            {"sort": "close_out", "note": "Made-up work is done."},
            f"{key}:paper",
            parent=UUID(project),
        )
    with cast.acting("planner", "planner") as ctx:
        carry_out(
            ctx,
            JobPaper,
            "send_back",
            paper,
            key=f"{key}:back",
            values={"sent_back_because": "No drawing attached."},
        )
    with cast.acting("planner", "planner") as ctx:
        change_project(ctx, UUID(project), {"contractor_id": second})
    with cast.outside("installer", first) as ctx:
        assert _seen(ctx, "projects.project", project) is None, "still sees it"
    with cast.outside("installer", second) as ctx:
        assert _seen(ctx, "projects.project", project) is not None
        assert _seen(ctx, "projects.job_paper", str(paper)) is None, (
            "reads the papers of the one before"
        )
    with cast.acting("planner", "planner") as ctx:
        carry_out(ctx, Project, "complete", UUID(project), key=f"{key}:done")
    with cast.outside("installer", second) as ctx:
        with pytest.raises(ActionRefused):
            create_own(
                ctx,
                kind("job_paper"),
                {"sort": "as_built", "note": "Made-up late paper."},
                f"{key}:late",
                parent=UUID(project),
            )
