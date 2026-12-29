"""Somebody new gets the joining list, their working days, their leave for the
year and their equipment, each by the road that record already has. The
list's tasks are then ticked, and the work e-mail confirmed on the record.
Here making mailboxes is off, so the box is made by hand at the provider;
``test_joiner_mailbox`` walks the other way.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.records import LeaveMovement, RotaShift
from dotmac_projects import checklists
from dotmac_projects.models import Project, ProjectTask
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR

RIGHTS = HR | {
    "party.party.read",
    "people.rota_pattern.read",
    "people.rota_pattern.change",
    "people.rota_shift.read",
    "people.rota_shift.change",
    "people.leave_type.read",
    "people.leave_type.change",
    "people.leave.grant",
    "assets.asset.read",
    "assets.asset.change",
    "assets.asset.use",
    "projects.project.read",
    "projects.task.read",
    "projects.task.change",
}
PLANNER = ("the planner", "planner")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E46")
def test_a_joiner_gets_shifts_leave_and_equipment(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    person = cast.person("second joiner")

    def new(name: str, code: str, given: dict[str, str]) -> None:
        with cast.staff("hr", RIGHTS) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    with cast.staff("hr", RIGHTS) as ctx:
        today = ctx.now.date()
        address = reached_at(ctx, person)
    # the company's own joining list, one step of which is the new person's own
    code = f"join-{held.run[:8]}"
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:list",
            "list",
            "project_template",
            given={
                "code": code,
                "name": "Joining",
                "owner_id": ctx.actor_id,
                "project_type_id": "",
                "sold_ref": "",
            },
        )
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:list-step",
            "list_step",
            "template_step",
            given={
                "template_id": held.ids["list"],
                "key": "desk",
                "title": "Desk ready",
                "assignee_id": "",
            },
        )
    with cast.staff("hr", RIGHTS) as ctx:
        upsert_by_key(
            ctx.db,
            checklists.DOMAIN,
            checklists.JOINING_LIST.key,
            code,
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("hr", RIGHTS) as ctx:
        upsert_by_key(
            ctx.db,
            checklists.DOMAIN,
            checklists.JOINER_STEPS.key,
            "desk",
            tenant_id=ctx.tenant_id,
        )
    new(
        "employee",
        "employee",
        {
            "contact": address,
            "use_them": "on",
            "joined_on": today.isoformat(),
        },
    )

    # the days they work
    week = "monday tuesday wednesday thursday friday saturday sunday"
    every_day = dict.fromkeys(week.split(), "true")
    new(
        "pattern",
        "rota_pattern",
        {"name": f"Days {held.run[:8]}", "starts": "08:00", "ends": "16:00"}
        | every_day,
    )
    with cast.staff("hr", RIGHTS) as ctx:
        carry_out(
            ctx,
            kind("employee").model,
            "plan_shifts",
            UUID(held.ids["employee"]),
            key=f"{key}:shifts",
            values={
                "pattern": held.ids["pattern"],
                "first": (today + timedelta(days=1)).isoformat(),
                "last": (today + timedelta(days=2)).isoformat(),
            },
        )

    # the year's leave
    new(
        "leave",
        "leave_type",
        {
            "code": f"A{held.run[:8]}",
            "name": f"Annual {held.run[:8]}",
            "days_a_year": "20",
        },
    )
    with cast.staff("hr", RIGHTS) as ctx:
        carry_out(
            ctx,
            kind("employee").model,
            "leave_days",
            UUID(held.ids["employee"]),
            key=f"{key}:days",
            values={
                "leave_kind": held.ids["leave"],
                "leave_year": str(today.year),
                "day_count": "",
                "cause": "grant",
            },
        )

    # what they work with
    new(
        "asset",
        "asset",
        {"name": "Made-up laptop", "serial_number": held.run[:10]},
    )
    with cast.staff("hr", RIGHTS) as ctx:
        out = {"holder": str(person), "place": "", "on": today.isoformat()}
        act(ctx, held, f"{key}:out", "asset", "asset", "hand_out", values=out)

    with cast.staff("hr", RIGHTS) as ctx:
        employee_id = UUID(held.ids["employee"])
        shifts = ctx.db.scalars(
            select(RotaShift).where(RotaShift.employee_id == employee_id)
        ).all()
        assert len(shifts) == 2
        days = ctx.db.scalars(
            select(LeaveMovement.days).where(LeaveMovement.employee_id == employee_id)
        ).all()
        assert sum(days) == 20
        asset = ctx.db.get(kind("asset").model, UUID(held.ids["asset"]))
        assert asset.custodian_id == person
        tasks = ctx.db.scalars(
            select(ProjectTask.title)
            .join(Project, Project.id == ProjectTask.project_id)
            .where(Project.about_id == person)
        ).all()
        assert sorted(tasks) == ["Desk ready", "Work mailbox made"]
        theirs = ctx.db.scalars(
            select(ProjectTask.title).where(ProjectTask.assignee_id == person)
        ).all()
        assert theirs == ["Desk ready"], "the named step is not the starter's"

    # the list is ticked off, and the address of the new mailbox kept
    with cast.staff("hr", RIGHTS) as ctx:
        for at, task_id in enumerate(
            ctx.db.scalars(
                select(ProjectTask.id)
                .join(Project, Project.id == ProjectTask.project_id)
                .where(Project.about_id == person)
            )
        ):
            held.ids[f"step{at}"] = str(task_id)
    for at in range(2):
        with cast.staff("hr", RIGHTS) as ctx:
            act(ctx, held, f"{key}:tick{at}", f"step{at}", "task", "done")
    address = f"joiner-{held.run[:8]}@example.com"
    with cast.staff("hr", RIGHTS) as ctx:
        carry_out(
            ctx,
            kind("employee").model,
            "work_email",
            UUID(held.ids["employee"]),
            key=f"{key}:mail",
            values={"work_address": address},
        )
    with cast.staff("hr", RIGHTS) as ctx:
        assert ctx.db.get(Party, person).email == address
        done = ctx.db.scalars(
            select(ProjectTask.status)
            .join(Project, Project.id == ProjectTask.project_id)
            .where(Project.about_id == person)
        ).all()
        assert set(done) == {"done"}, done
