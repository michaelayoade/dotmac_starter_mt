"""An internal project: started, a task given and done, the hours on it noted
and approved, the cost set against the budget, the project completed.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.costs import project_money
from dotmac_projects.models import ProjectTask
from sqlalchemy import select

from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, pressable

RIGHTS = frozenset(
    {
        "party.party.read",
        "projects.project.read",
        "projects.project.change",
        # opened by project.change for a person; a walk names it (D-1656)
        "projects.budget.read",
        "projects.task.read",
        "projects.task.change",
        "projects.time.read",
        "projects.time.record",
        "projects.time.approve",
        "projects.hours_cost.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E70")
def test_a_project_runs_to_its_end(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    me = cast.person("the one person")
    with cast.staff("project lead", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"P{held.run[:6]}",
                "name": "Made-up move",
                "owner_id": str(me),
                "template_id": "",
                "project_type_id": "",
                "customer_id": "",
                "about_id": "",
                "budget_currency": "NGN",
                "budget_amount": "1000",
            },
        )
    with cast.staff("project lead", RIGHTS) as ctx:
        act(ctx, held, f"{key}:start", "project", "project", "start")
    with cast.staff("project lead", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:task",
            "task",
            "task",
            given={
                "project_id": held.ids["project"],
                "assignee_id": str(me),
                "parent_task_id": "",
                "title": "Pack the store",
            },
        )
    with cast.staff("project lead", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:time",
            "time",
            "time_entry",
            given={
                "project_id": held.ids["project"],
                "task_id": held.ids["task"],
                "worked_on": ctx.now.date().isoformat(),
                "hours": "2",
            },
        )
    with cast.staff("project lead", RIGHTS) as ctx:
        act(ctx, held, f"{key}:yes", "time", "time_entry", "approve")
    with cast.staff("project lead", RIGHTS) as ctx:
        assert "approve" not in pressable(ctx, "time_entry", held.ids["time"])
        act(ctx, held, f"{key}:done", "task", "task", "done")
        money = project_money(ctx, held.ids["project"], limit=50, offset=0)
        assert {"budget", "left"} <= {line.id for line in money}, money
    with cast.staff("project lead", RIGHTS) as ctx:
        act(ctx, held, f"{key}:end", "project", "project", "complete")
    with cast.staff("project lead", RIGHTS) as ctx:
        assert "complete" not in pressable(ctx, "project", held.ids["project"])


@pytest.mark.journey("E68")
def test_a_project_from_a_template_with_a_milestone(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    me = str(cast.person("the one person"))
    rights = RIGHTS | {
        f"projects.{name}.{right}"
        for name in ("project_template", "template_step", "project_member", "milestone")
        for right in ("read", "change")
    }

    def new(name: str, code: str, /, **given: str) -> None:
        with cast.staff("project lead", rights) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    new(
        "template",
        "project_template",
        code=f"T{held.run[:6]}",
        name="Office move",
        owner_id=me,
        project_type_id="",
        sold_ref="",
    )
    new(
        "step",
        "template_step",
        template_id=held.ids["template"],
        key="pack",
        title="Pack the store",
        assignee_id=me,
    )
    new(
        "project",
        "project",
        code=f"Q{held.run[:6]}",
        name="Second move",
        owner_id=me,
        template_id=held.ids["template"],
        project_type_id="",
        customer_id="",
        about_id="",
    )
    new(
        "member",
        "project_member",
        project_id=held.ids["project"],
        person_id=me,
        role="Lead",
    )
    with cast.staff("project lead", rights) as ctx:
        due = ctx.now.date().isoformat()
    new(
        "milestone",
        "milestone",
        project_id=held.ids["project"],
        name="Store empty",
        due_on=due,
    )
    with cast.staff("project lead", rights) as ctx:
        act(ctx, held, f"{key}:reached", "milestone", "milestone", "achieve")
    with cast.staff("project lead", rights) as ctx:
        titles = ctx.db.scalars(
            select(ProjectTask.title).where(
                ProjectTask.project_id == UUID(held.ids["project"])
            )
        ).all()
        assert list(titles) == ["Pack the store"], "the template's step made no task"
        row = ctx.db.get(kind("milestone").model, UUID(held.ids["milestone"]))
        assert row.status == "achieved", "not reached"
