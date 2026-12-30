"""An installation project of a sort that has its days: it gets a day to be done
by and the contractor who delivers it sees it; its tasks have who does each, a
priority and one waits for the other, people write on it and a paper is added to
a task; when the day has passed the lead is told once; the other application
reads the project, with no person, customer or money.

Stood in: the mail server, the clock, the file store, the other application (a
reader in this process) and the secret keys are hashed with. The contractor and
their contract are written by the kit. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_files import cleanup
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_kernel.doctype_resource import add_staff_file
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects import conversation, project_share
from dotmac_projects.settings import CONTRACTORS_SEE, TELL_DEADLINES

from tests.scenarios.access import ADMIN, addressed
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.other_app import connection_key, hashing_keys, reading
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.test_contractor_project import _seen

_PAPER = b"%PDF-1.4\n% made-up drawing\nstartxref\n0\n%%EOF\n"

_LEAD = ("lead", "team_lead")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with hashing_keys():
        yield made
    made.close()


@pytest.mark.journey("J45")
def test_a_project_of_a_sort_has_its_day(
    cast: Cast, database: dict[str, str], tmp_path: Path
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    lead, address = addressed(cast, *_LEAD, held.run)
    worker = cast.hired("worker", "staff")
    name = f"One home {held.run[:8]}"
    contractor = cast.contractor("contractor")
    cast.switch_on(CONTRACTORS_SEE)

    def new(record: str, what: str, **given: str) -> None:
        with cast.acting(*_LEAD) as ctx:
            make(ctx, held, f"{key}:{record}", record, what, given=given)

    def press(record: str, what: str, action: str, turn: str, **values: str) -> None:
        with cast.acting(*_LEAD) as ctx:
            act(ctx, held, f"{key}:{turn}", record, what, action, values=values or None)

    new(
        "sort",
        "project_type",
        name=f"Installation {held.run[:8]}",
        days_to_finish="2",
    )
    new(
        "project",
        "project",
        code=f"I{held.run[:6]}",
        name=name,
        owner_id=str(lead),
        project_type_id=held.ids["sort"],
        template_id="",
        customer_id="",
        about_id="",
        contractor_id=str(contractor),
    )
    press("project", "project", "start", "start")
    with cast.outside("installer", contractor) as ctx:
        theirs = _seen(ctx, "projects.project", held.ids["project"])
        assert theirs is not None, "the contractor doesn't see their project"
    with cast.acting(*_LEAD) as ctx:
        row = ctx.db.get(kind("project").model, held.ids["project"])
        assert row is not None and row.due_at is not None, "no day to be done by"
        due = row.due_at
        assert due.date() > ctx.now.date(), due
        ahead = due.date() - ctx.now.date()

    for record, title, priority in (
        ("survey", "Survey the house", "normal"),
        ("fit", "Fit the box", "high"),
    ):
        new(
            record,
            "task",
            project_id=held.ids["project"],
            title=title,
            assignee_id=str(worker),
            priority=priority,
            parent_task_id="",
        )
    new(
        "after",
        "task_dependency",
        task_id=held.ids["fit"],
        depends_on_task_id=held.ids["survey"],
        dependency_type="finish_to_start",
    )
    press("project", "project", "comment", "said", body="The van is booked")
    press("fit", "task", "comment", "asked", body="Which wall?")
    with cast.acting(*_LEAD) as ctx:
        page = {"limit": 10, "offset": 0}
        said = conversation.project_comments(ctx, held.ids["project"], **page)
        assert [line.text for line in said] == ["The van is booked"]
        asked = conversation.task_comments(ctx, held.ids["fit"], **page)
        assert [line.text for line in asked] == ["Which wall?"]
        fit = ctx.db.get(kind("task").model, held.ids["fit"])
        assert fit is not None and str(fit.priority) == "high"
        assert fit.assignee_id == worker

    # a paper on the task, added and taken on the task's own page
    provider = LocalDiskStorageProvider(tmp_path)
    task, what = UUID(held.ids["fit"]), kind("task").code
    with planted(cleanup, "_PROVIDERS", {provider.code: provider}):
        with cast.acting(*_LEAD) as ctx:
            add_staff_file(ctx, kind("task"), task, [_PAPER])
        with cast.acting(*_LEAD) as ctx:
            road = record_files_road()
            assert road is not None and road.staff_take is not None
            ((added, _, _),) = road.staff_named(ctx, what, task)
            copy = road.staff_take(ctx, what, task, added)
            assert copy.status_code == 200, copy.status_code
            assert copy.headers["content-length"] == str(len(_PAPER))

    with cast.acting(*ADMIN) as ctx:
        upsert_by_key(
            ctx.db,
            TELL_DEADLINES.domain,
            TELL_DEADLINES.key,
            True,
            tenant_id=ctx.tenant_id,
        )
    with mail_server(cast, database) as mail:
        mail.deliver()  # what earlier steps queued
        cast.run_job("projects", "tell_deadlines")
        early = [one for one in mail.deliver() if name in one.subject]
        assert not early, "told before the day passed"
        passed = ahead + timedelta(days=1)
        cast.run_job("projects", "tell_deadlines", later=passed)
        cast.run_job("projects", "tell_deadlines", later=passed)
        told = [one.address for one in mail.deliver() if name in one.subject]
        assert told == [address], f"told: {told}"

    # the other application reads the project, with a key made for it
    cast.run_job("projects", "project_share")
    read_key = connection_key(cast, held, f"{key}:key", project_share.READ_SCOPE)
    with cast.acting(*_LEAD) as ctx:
        row = ctx.db.get(kind("project").model, held.ids["project"])
        said = (row.code, row.name, str(row.status))
    with reading(cast, project_share.RESOURCE, read_key) as other:
        assert other.ask("made-up-wrong-key").status_code == 401
        (copy,) = [one for one in other.changes() if one["number"] == said[0]]
    assert (copy["number"], copy["name"], copy["status"]) == said, copy
    assert set(copy) <= {
        "number",
        "name",
        "status",
        "starts_on",
        "due_on",
        "completed_on",
    }, "more than the project's own facts travels"
    assert copy["due_on"], "the day it is due doesn't travel"
