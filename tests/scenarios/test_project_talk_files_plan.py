"""An internal project's everyday work: a comment on the project and on a task,
a file on the project, tasks brought in from a file, and one task waiting for
another, as the plan over time draws it. Written new, not run.

The plan over time is drawn by the page's own handler: its bars, who does each
and what waits for what. Only the template is not drawn.

Stood in: the job runner of the import, and the places the application keeps
files (a folder of the test).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from dotmac_files import LocalDiskStorageProvider
from dotmac_imports import host, pages, tasks
from dotmac_imports.access import ImportCaller
from dotmac_imports.contracts import ImportMode
from dotmac_imports.kinds import get_kind
from dotmac_imports.values import Formats
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.doctype_resource import staff_files_open
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.person_now import person_now
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.testing.commands import planted, refused_saying, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects import conversation, plan
from dotmac_projects.models import ProjectTask
from dotmac_staff_workspace import planning_pages
from sqlalchemy import select
from starlette.requests import Request

from app.example.main import app
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.signed_in import not_drawn

_BOSS = ("first administrator", "staff")
_LEAD = ("lead", "team_lead")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E68")
def test_talk_files_imports_and_the_plan(cast: Cast, tmp_path: Path) -> None:
    folder = LocalDiskStorageProvider(tmp_path)
    with planted(host, "application_storage", lambda: folder):
        _walk(cast)


def _walk(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    lead = cast.hired(*_LEAD)
    worker = cast.hired("worker", "staff")
    code = f"P{held.run[:6]}"

    def new(name: str, what: str, /, **given: str) -> None:
        with cast.acting(*_LEAD) as ctx:
            make(ctx, held, f"{key}:{name}", name, what, given=given)

    def press(name: str, what: str, action: str, step: str, **values: str) -> None:
        with cast.acting(*_LEAD) as ctx:
            act(ctx, held, f"{key}:{step}", name, what, action, values=values or None)

    new(
        "project",
        "project",
        code=code,
        name="Made-up move",
        owner_id=str(lead),
        template_id="",
        project_type_id="",
        customer_id="",
        about_id="",
    )
    press("project", "project", "start", "start")
    with cast.acting(*_LEAD) as ctx:
        first = ctx.now.date() + timedelta(days=1)
    for name, title, day in (
        ("pack", "Pack the store", 0),
        ("carry", "Carry it over", 2),
    ):
        new(
            name,
            "task",
            starts_at=f"{first + timedelta(days=day)}T09:00",
            due_at=f"{first + timedelta(days=day + 1)}T17:00",
            project_id=held.ids["project"],
            assignee_id=str(worker),
            parent_task_id="",
            title=title,
        )

    # said on the project and on a task
    press("project", "project", "comment", "said", body="The van is booked")
    press("pack", "task", "comment", "asked", body="Which shelves first?")
    with cast.acting(*_LEAD) as ctx:
        page = {"limit": 10, "offset": 0}
        said = conversation.project_comments(ctx, held.ids["project"], **page)
        assert [line.text for line in said] == ["The van is booked"]
        asked = conversation.task_comments(ctx, held.ids["pack"], **page)
        assert [line.text for line in asked] == ["Which shelves first?"]

    # a file on the project's page
    road, item = record_files_road(), kind("project")
    assert road is not None and road.add is not None
    record = UUID(held.ids["project"])
    with cast.acting(*_LEAD) as ctx:

        def open_(lock: bool) -> None:
            staff_files_open(ctx, item, record, lock=lock)

        open_(False)
        content = b"%PDF-1.4\n% floor plan\nstartxref\n0\n%%EOF\n"
        file_id = road.add(ctx, item.code, record, [content], open_)
    with cast.acting(*_LEAD) as ctx:
        assert road.removable is not None
        assert file_id in road.removable(ctx, item.code, record)

    _imported(cast, held, code)

    # one waits for the other: it isn't done before, and the plan says so
    press("carry", "task", "wait_for", "waits", task=held.ids["pack"])
    with (
        refused_saying("It waits for another task."),
        cast.acting(*_LEAD) as ctx,
    ):
        act(ctx, held, f"{key}:early", "carry", "task", "done")
    with cast.acting(*_LEAD) as ctx:
        lines = _plan(ctx, held.ids["project"])
        name = ctx.db.get(Party, worker).display_name
    assert [line["title"] for line in lines] == ["Pack the store", "Carry it over"]
    assert [line["after"] for line in lines] == [[], ["Pack the store"]]
    assert {line["person"] for line in lines} == {name}
    press("pack", "task", "done", "packed")
    press("carry", "task", "done", "carried")


def _plan(ctx: ListContext, project_id: str) -> list[dict[str, Any]]:
    """The bars the project's plan page is given, by the page's own handler.
    Only its template is not drawn."""
    tenant = SimpleNamespace(id=ctx.tenant_id)
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "server": ("walk.invalid", 443),
            "path": plan.PLAN.address,
            "root_path": "",
            "query_string": f"project_id={project_id}&view=bars".encode(),
            "headers": [],
            "app": app,
            "router": app.router,
            "state": {"tenant": tenant},
        }
    )
    with planted(planning_pages, "render", not_drawn):
        party = ctx.db.get(Party, ctx.actor.id)
        shown = planning_pages.get(request, plan.PLAN, ctx.db, tenant, party)
    return shown.context["lines"]


def _imported(cast: Cast, held: Held, code: str) -> None:
    """Two tasks of the project brought in from a file, by the import's pages."""
    declared = get_kind(kind("task").code)
    me = cast.hired(*_BOSS)
    sessions = SimpleNamespace(
        transaction=lambda: tenant_session(cast.engine, cast.organisation)
    )

    def at(ctx):  # type: ignore[no-untyped-def]
        return pages.Person(
            ctx.db,
            host.the_host(),
            ImportCaller(ctx.tenant_id, me, partial(person_now, audience=STAFF)),
            "Made-up importer",
        )

    def worker(run_id: UUID) -> None:
        with job_run("imports.advance"):
            tasks.advance(
                sessions,
                tasks.RunArgs(run_id=run_id),
                SimpleNamespace(tenant_id=cast.organisation),
            )

    data = f"Project,Title\n{code},Label the boxes\n{code},Hand back the keys\n"
    with cast.acting(*_BOSS) as ctx:
        begun = pages.begin(
            at(ctx),
            kind_code=declared.code,
            upload=pages.Upload("tasks.csv", data.encode()),
            mode=ImportMode.ALL_OR_NOTHING.value,
            sheet="",
            heading_row=1,
            formats=Formats("iso", "point"),
            choices={},
        )
    assert not begun.match, "the columns are named as the fields are"
    worker(begun.run_id)
    with cast.acting(*_BOSS) as ctx:
        applied = pages.import_checked(at(ctx), begun.run_id)
    worker(applied)
    with cast.acting(*_LEAD) as ctx:
        titles = ctx.db.scalars(
            select(ProjectTask.title).where(
                ProjectTask.tenant_id == ctx.tenant_id,
                ProjectTask.project_id == UUID(held.ids["project"]),
            )
        ).all()
        assert {"Label the boxes", "Hand back the keys"} <= set(titles)
