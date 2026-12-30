"""A finished job is reviewed by the company's points, approval waits for them
where asked, and a follow-up visit is made from it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.definitions import VisitReview
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import REVIEW_BEFORE_APPROVAL
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.teams import technician_in_a_team

#: keeps the review points, dispatches and reviews (D-1349)
PLANNER = ("planner", "planner")


def _next_week(ctx: object) -> str:
    """A planned start still ahead, whatever day the walk runs."""
    day = (ctx.now + timedelta(days=7)).date()  # type: ignore[attr-defined]
    return f"{day.isoformat()}T09:00:00+00:00"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J2", part=True)
def test_a_finished_job_is_reviewed_and_followed_up(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    cast.switch_on(REVIEW_BEFORE_APPROVAL)
    technician = technician_in_a_team(cast, held, key)
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:point",
            "point",
            "review_point",
            given={"name": f"Made-up point {held.run[:8]}"},
        )
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"title": "Made-up repair", "warehouse_id": ""},
        )
    visit = UUID(held.ids["visit"])
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:plan",
            values={
                "installer": str(technician),
                "scheduled_start": _next_week(ctx),
            },
        )
        for step in ("start", "complete"):
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}")
    with cast.acting(*PLANNER) as ctx:
        carry_out(ctx, WorkOrder, "review", visit, key=f"{key}:review")
        line = ctx.db.scalars(
            select(VisitReview).where(VisitReview.work_order_id == visit)
        ).one()
        assert line.result == "not_reviewed"
        with pytest.raises(ConflictError):
            carry_out(ctx, WorkOrder, "approve", visit, key=f"{key}:too-early")
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "follow_up",
            visit,
            key=f"{key}:follow",
            reason="The first made-up job was not good enough.",
            values={"left_to_do": "One made-up thing is left."},
        )
        follow = ctx.db.scalars(
            select(WorkOrder).where(WorkOrder.follows_id == visit)
        ).one()
        assert follow.status == "draft" and follow.installer_id is None
        assert follow.description == "One made-up thing is left.", "the reason shows"
        with pytest.raises(ConflictError):
            carry_out(
                ctx,
                WorkOrder,
                "follow_up",
                visit,
                key=f"{key}:twice",
                reason="Again.",
                values={"left_to_do": "Again."},
            )
