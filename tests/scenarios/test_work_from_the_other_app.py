"""A project of the other application arrives here as an offer, is accepted,
and from then on is written there: by hand here it can't be renamed, and a
change there is taken by a person. Written new, not run.

Known stop: D-1362, no role of the pack may accept the offer. Their tickets,
tasks and visits are not copied here: ``test_job_of_the_other_app`` walks how
one is found and named.

Stand-in: the other application's list, served on this computer to the real
feed connector; the key the connection's secret is sealed with is made up.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.models import Project
from dotmac_projects.project_offers import OfferStanding, ProjectOffer
from sqlalchemy import select

from tests.scenarios.journey import Held, act, kind
from tests.scenarios.other_app import keeping, sealing
from tests.scenarios.people import Cast

_PLANNER = ("planner", "planner")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(cast):
        yield made
    made.close()


def _said(number: str, name: str, status: str) -> dict[str, str | None]:
    today = datetime.now(UTC).date()
    return {
        "number": number,
        "name": name,
        "status": status,
        "starts_on": today.isoformat(),
        "due_on": (today + timedelta(days=30)).isoformat(),
        "completed_on": today.isoformat() if status == "completed" else None,
    }


@pytest.mark.journey("E69")
def test_their_project_is_kept_here(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    number = f"SUB-{held.run[:6]}"
    with keeping(cast, held, "projects", "projects") as (theirs, read):
        theirs.publish(("p-1", 1, _said(number, "Fibre to the estate", "active")))
        read()
        with cast.acting(*_PLANNER) as ctx:
            held.ids["offer"] = str(_offer(ctx).id)
            act(ctx, held, f"{key}:accept", "offer", "project_offer", "take_new")
            offer = _offer(ctx)
            assert offer.standing == OfferStanding.ACCEPTED
            project = ctx.db.get(Project, offer.project_id)
            assert (project.code, project.name, project.status) == (
                number,
                "Fibre to the estate",
                "active",
            )
            held.ids["project"] = str(project.id)

        # written there: not by hand here
        with (
            refused_saying("The other application writes this"),
            cast.acting(*_PLANNER) as ctx,
        ):
            item = kind("project")
            row = held.ids["project"]
            save(
                ctx,
                item,
                row,
                {"name": "Renamed here"},
                {},
                item.kind.declared.spec.version.read(ctx, row),
                key=f"{key}:rename",
            )

        theirs.publish(
            ("p-1", 2, _said(number, "Fibre to the estate, done", "completed"))
        )
        read()
        with cast.acting(*_PLANNER) as ctx:
            assert _offer(ctx).standing == OfferStanding.CHANGED
            project = ctx.db.get(Project, UUID(held.ids["project"]))
            assert project.status == "active", "written before somebody took it"
            act(ctx, held, f"{key}:take", "offer", "project_offer", "take_change")
            ctx.db.expire_all()
            project = ctx.db.get(Project, UUID(held.ids["project"]))
            assert project.status == "completed"
            assert project.name == "Fibre to the estate, done"


def _offer(ctx) -> ProjectOffer:  # type: ignore[no-untyped-def]
    ctx.db.expire_all()
    return ctx.db.scalars(
        select(ProjectOffer).where(ProjectOffer.tenant_id == ctx.tenant_id)
    ).one()
