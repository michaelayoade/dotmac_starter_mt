"""A project template with its steps is kept; a project made from it gives its
task a day to be done by, the field work is sent back once and then accepted, a
milestone is reached and the project is completed.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast

PROJECTS = frozenset(
    {
        "projects.project.read",
        "projects.project.change",
        "projects.project_template.read",
        "projects.project_template.change",
        "projects.template_step.read",
        "projects.template_step.change",
        "projects.task.read",
        "projects.task.change",
        "projects.milestone.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J45")
def test_an_installation_runs_as_a_project(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    code = f"P{held.run[:6]}"
    with cast.staff("projects", PROJECTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:template",
            "template",
            "project_template",
            given={"code": code, "name": "Fibre installation"},
        )
        make(
            ctx,
            held,
            f"{key}:step",
            "step",
            "template_step",
            given={
                "template_id": held.ids["template"],
                "key": "survey",
                "title": "Survey",
                "days": "2",
            },
        )
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": code,
                "name": "One home",
                "template_id": held.ids["template"],
            },
        )
        task = kind("task").model
        held.ids["task"] = str(
            ctx.db.scalars(
                select(task.id).where(task.project_id == held.ids["project"])
            ).one()
        )
        due = ctx.db.get(task, held.ids["task"]).due_at
        assert due is not None and due.date() > today, due
        make(
            ctx,
            held,
            f"{key}:milestone",
            "milestone",
            "milestone",
            given={
                "project_id": held.ids["project"],
                "name": "Connected",
                "due_on": today.isoformat(),
            },
        )
    why = {"set_sent_back_because": "No photo of the fitted box"}
    for turn, (name, step, answers) in enumerate(
        (
            ("project", "start", None),
            ("task", "start", None),
            ("task", "review", None),
            ("task", "send_back", why),
            ("task", "start", None),
            ("task", "review", None),
            ("task", "done", None),
            ("milestone", "achieve", None),
            ("project", "complete", None),
        )
    ):
        with cast.staff("projects", PROJECTS) as ctx:
            act(ctx, held, f"{key}:{turn}", name, name, step, values=answers)
    with cast.staff("projects", PROJECTS) as ctx:
        row = ctx.db.get(kind("project").model, held.ids["project"])
        assert str(row.status).endswith("completed"), row.status
