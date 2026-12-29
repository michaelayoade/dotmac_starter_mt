"""My work today: a lead nobody has stands in the free list; taking it moves it
into one's own, and closing it clears it. A task and a visit stand in the same
list of the person who has them, with their days. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.waiting import FREE, MINE, work_items
from dotmac_work_orders.models import WorkOrder

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import DISPATCH, OFFICE, OPEN_CUSTOMER, SALES, of
from tests.scenarios.selling import _customer, party_of
from tests.scenarios.teams import technician_in_a_team


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J75")
def test_a_lead_is_taken_and_closed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    rights = SALES | {"sales.lead.take"}
    with cast.staff("sales", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:lead",
            "lead",
            "lead",
            given={"title": f"Made-up enquiry {held.run[:6]}", "owner_id": ""},
        )
    lead = held.ids["lead"]
    with cast.staff("sales", rights) as ctx:
        assert lead in {i.record_id for i in work_items(ctx, FREE)}, "not offered"
        assert lead not in {i.record_id for i in work_items(ctx, MINE)}
        act(ctx, held, f"{key}:take", "lead", "lead", "take")
    with cast.staff("sales", rights) as ctx:
        assert lead in {i.record_id for i in work_items(ctx, MINE)}, "taken, not mine"
        act(
            ctx,
            held,
            f"{key}:lost",
            "lead",
            "lead",
            "lost",
            values={"why": "No longer wanted"},
        )
    with cast.staff("sales", rights) as ctx:
        assert lead not in {i.record_id for i in work_items(ctx, MINE)}, "left open"


@pytest.mark.journey("J75")
def test_a_task_and_a_visit_stand_in_one_list_with_their_days(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = technician_in_a_team(cast, held, key)
    due = datetime.now(UTC) + timedelta(days=2)
    start = datetime.now(UTC) + timedelta(days=1)
    with cast.staff("office", of(OFFICE, OPEN_CUSTOMER)) as ctx:
        _customer(ctx, held, f"{key}:customer")
    manager = {
        "party.party.read",
        "projects.project.read",
        "projects.project.change",
        "projects.task.read",
        "projects.task.change",
    }
    with cast.staff("projects", manager) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={"code": f"P{held.run[:6]}", "name": "One home"},
        )
        make(
            ctx,
            held,
            f"{key}:task",
            "task",
            "task",
            given={
                "project_id": held.ids["project"],
                "title": "Draw the route",
                "assignee_id": str(worker),
                "due_at": due.isoformat(),
            },
        )
    with cast.staff("dispatch", DISPATCH) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "public_id": f"V-{held.run[:6]}",
                "title": "Repair",
                "customer_id": party_of(ctx, held.ids["customer"]),
                "warehouse_id": "",
            },
        )
    with cast.staff("dispatch", DISPATCH) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            UUID(held.ids["visit"]),
            key=f"{key}:plan",
            values={
                "installer": str(worker),
                "scheduled_start": start.isoformat(),
                "scheduled_end": (start + timedelta(hours=2)).isoformat(),
            },
        )
    mine = {held.ids["task"], held.ids["visit"]}
    reads = {
        "staff_workspace.work.read",
        "projects.task.read",
        "work_orders.visit.read",
    }
    with cast.staff("technician", reads) as ctx:
        rows = {i.record_id: i for i in work_items(ctx, MINE)}
        assert mine <= set(rows), "a task and a visit are not both listed"
        for record, day in ((held.ids["task"], due), (held.ids["visit"], start)):
            said = rows[record].due
            assert said is not None, "listed without its day"
            assert abs(said - day) < timedelta(seconds=1)
    with cast.staff("a colleague", reads) as ctx:
        assert not mine & {i.record_id for i in work_items(ctx, MINE)}
    # without the right to see tasks and visits, neither is listed
    with cast.staff("technician", {"staff_workspace.work.read"}) as ctx:
        assert not mine & {i.record_id for i in work_items(ctx, MINE)}
