"""The causes of a step's moves from outside its own page: a staff list of
joining and leaving steps, and a visit sent back as not good."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from types import SimpleNamespace

from dotmac_kernel.testing.kind_conformance import World, arranged
from dotmac_projects import finishing, service
from dotmac_projects.contracts import ProjectCreate, TaskCreate
from dotmac_projects.models import ProjectTask

from tests.causes_kit import Recipe


def _on_the_list(code: str, status: str) -> Callable[[World], str]:
    """Pressed on the list by who may for that list; the list's own check of
    that person has its own test."""

    def make(world: World) -> str:
        with world.context(world.organisation, frozenset()) as ctx:
            project = service.create_project(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=ProjectCreate(code=f"kit-{uuid.uuid4().hex[:8]}", name="Kit"),
            )
            task = service.create_task(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=TaskCreate(project_id=project.id, title="Kit"),
            )
            with arranged(ProjectTask):
                task.status = status
                ctx.db.flush()
            refused = service.work_list_step(
                ctx.db,
                tenant_id=ctx.tenant_id,
                task_id=task.id,
                code=code,
                reason="Kit",
                now=ctx.now,
                actor_id=ctx.actor_id,
                check=lambda held: None,
            )
            assert refused is None, refused
            return str(task.id)

    return make


def _visit_sent_back(world: World) -> str:
    """The step a visit finished, and then the visit is sent back: both by the
    events the visit's owner sends."""
    with world.context(world.organisation, frozenset()) as ctx:
        task = service.create_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaskCreate(project_id=None, title="Kit"),
        )
        event = SimpleNamespace(
            tenant_id=ctx.tenant_id, payload={"task_id": str(task.id)}
        )
        finishing.visit_done(event, ctx.db)
        finishing.visit_sent_back(event, ctx.db)
        return str(task.id)


RECIPES: tuple[Recipe, ...] = (
    ("task", "reopen", "visit_sent_back", _visit_sent_back),
    ("task", "done", "staff_list", _on_the_list("done", "review")),
    ("task", "send_back", "staff_list", _on_the_list("send_back", "review")),
    ("task", "reopen", "staff_list", _on_the_list("reopen", "done")),
)
