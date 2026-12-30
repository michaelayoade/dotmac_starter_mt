"""Somebody new marks their own joining step done on their own page. A step that
proves something, or that somebody else does, is not theirs to mark; who marked
it stands on the task, and it can be put back. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects import checklists
from dotmac_projects.contracts import TemplateDefinition, TemplateTask
from dotmac_projects.finishing import marked_done_by, visit_done
from dotmac_projects.models import Project, ProjectTask, ProjectTemplateTask
from dotmac_projects.service import create_template
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR

KEEPS = frozenset(
    {"projects.project.read", "projects.task.read", "projects.task.change"}
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E46")
def test_a_starter_marks_only_their_own_step(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    person = cast.person("new starter")
    code = f"join-{held.run[:8]}"
    steps = {"read": "Read the rules", "card": "Identity card", "desk": "Desk ready"}
    with cast.staff("hr", HR) as ctx:
        made = create_template(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition=TemplateDefinition(
                code,
                "Joining",
                tuple(TemplateTask(key=k, title=title) for k, title in steps.items()),
            ),
        )
        # the card is collected in its step
        ctx.db.scalars(
            select(ProjectTemplateTask).where(
                ProjectTemplateTask.template_id == made.id,
                ProjectTemplateTask.key == "card",
            )
        ).one().document = "Identity card"
        for spec, value in (
            (checklists.JOINING_LIST, code),
            (checklists.JOINER_STEPS, "read, card"),
        ):
            upsert_by_key(
                ctx.db, checklists.DOMAIN, spec.key, value, tenant_id=ctx.tenant_id
            )
    with cast.staff("hr", HR) as ctx:
        today = ctx.now.date()
        given = {
            "contact": reached_at(ctx, person),
            "use_them": "on",
            "joined_on": today.isoformat(),
        }
        make(ctx, held, f"{key}:employee", "employee", "employee", given=given)
    with cast.staff("keeper", KEEPS) as ctx:
        tasks: dict[str, UUID] = {
            row.title: row.id
            for row in ctx.db.execute(
                select(ProjectTask.title, ProjectTask.id)
                .join(Project, Project.id == ProjectTask.project_id)
                .where(Project.about_id == person)
            )
        }

    def marks(who: UUID, title: str) -> None:
        with cast.outside(OWN, who) as ctx:
            carry_out(
                ctx,
                ProjectTask,
                "own_done",
                tasks[title],
                key=f"{key}:{uuid4().hex}",
            )

    for who, title in (
        (cast.person("somebody else"), "Read the rules"),
        (person, "Identity card"),  # proves something: handed in, then checked
        (person, "Desk ready"),  # not named as the starter's
        (person, "Work mailbox made"),
    ):
        with pytest.raises((ConflictError, NotFoundError)):
            marks(who, title)
    # nor the keeper's: theirs is "Done"
    with (
        pytest.raises(ConflictError, match="Somebody else marks this done"),
        cast.staff("keeper", KEEPS) as ctx,
    ):
        carry_out(
            ctx,
            ProjectTask,
            "own_done",
            tasks["Read the rules"],
            key=f"{key}:keeper",
        )
    marks(person, "Read the rules")

    held.ids["task"] = str(tasks["Read the rules"])
    step = tasks["Read the rules"]

    def done_by(ctx: ListContext) -> dict[UUID, str]:
        scope = SimpleNamespace(tenant_id=ctx.tenant_id)
        return marked_done_by(ctx.db, scope, [step], None)

    with cast.staff("keeper", KEEPS) as ctx:
        assert ctx.db.get(ProjectTask, step).status == "done"
        assert done_by(ctx)[step], "who marked it is not said"
        act(ctx, held, f"{key}:back", "task", "task", "reopen")
    with cast.staff("keeper", KEEPS) as ctx:
        task = ctx.db.get(ProjectTask, tasks["Read the rules"])
        assert task.status == "todo"
        for title in ("Identity card", "Desk ready", "Work mailbox made"):
            assert ctx.db.get(ProjectTask, tasks[title]).status == "todo"

    # reopened, then finished by its visit: nobody pressed, nobody is named
    with cast.staff("keeper", KEEPS) as ctx:
        later = (ctx.now + timedelta(hours=1)).isoformat()
        heard = SimpleNamespace(
            tenant_id=ctx.tenant_id, payload={"task_id": str(step), "done_at": later}
        )
        visit_done(heard, ctx.db)
        assert ctx.db.get(ProjectTask, step).status == "done"
        assert done_by(ctx) == {}
