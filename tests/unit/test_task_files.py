"""Staff add files on a task's page until it is cancelled; the person a task is
for still adds their own only while it is open."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.doctype import STAFF
from dotmac_kernel.exceptions import ConflictError
from dotmac_projects import records
from dotmac_projects.contracts import TaskFileReaders, TaskStatus
from dotmac_projects.definitions import ProjectTask


def test_staff_files_are_taken_on_a_task_until_it_is_cancelled() -> None:
    kind = ProjectTask.__kind__

    assert set(kind.files or ()) == {str(s.value) for s in TaskStatus} - {"canceled"}
    (own,) = [said for said in kind.shown if said.audience == STAFF]
    assert "done" not in own.attaches and "review" not in own.attaches


@pytest.mark.parametrize("added", [True, False])
def test_only_who_reads_a_tasks_files_adds_or_takes_them_off(
    monkeypatch: pytest.MonkeyPatch, added: bool
) -> None:
    newcomer, staff_task = uuid4(), uuid4()
    rule = TaskFileReaders(
        "people",
        "people.private.read",
        lambda db, tenant, task: frozenset({newcomer}) if task == staff_task else None,
    )
    monkeypatch.setattr(records, "active_contributions", lambda point: [rule])

    def told(actor, task, *holds: str) -> None:
        ctx = SimpleNamespace(
            db=SimpleNamespace(get=lambda *a: SimpleNamespace(status="open")),
            tenant_id=uuid4(),
            actor_id=str(actor),
            can=lambda right: right in holds,
        )
        records.task_files_told(ctx, task, uuid4(), added)

    with pytest.raises(ConflictError):  # a planner, on a colleague's papers
        told(uuid4(), staff_task)
    told(uuid4(), staff_task, "people.private.read")
    told(newcomer, staff_task)
    told(uuid4(), uuid4())  # an ordinary task of a project
    assert records.file_rights() == ("people.private.read",)


def test_a_done_task_keeps_its_papers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, "active_contributions", lambda point: [])
    done = SimpleNamespace(status=TaskStatus.DONE)
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: done),
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
        can=lambda right: True,
    )
    with pytest.raises(ConflictError):
        records.task_files_told(ctx, uuid4(), uuid4(), False)
    records.task_files_told(ctx, uuid4(), uuid4(), True)  # adding stays possible
