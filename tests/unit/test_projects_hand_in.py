"""A person hands the document of their own task in; whoever hires checks it.
Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.doctype import OWN_ACTIONS, OWN_KINDS
from dotmac_projects.models import ProjectTask


def test_a_person_only_hands_in_or_marks_their_own_step() -> None:
    assert OWN_KINDS["projects.task"] == "assignee_id"
    assert OWN_ACTIONS["projects.task"] == {"hand_in", "own_done"}
    assert ProjectTask.__table__.c.sent_back_because.nullable


def _see(monkeypatch, about, person, rights) -> bool:
    from dotmac_projects import files
    from dotmac_projects.contracts import TaskFileReaders

    readers = TaskFileReaders("people", "people.private.read", lambda *_: about)
    monkeypatch.setattr(files, "active_contributions", lambda _point: [readers])
    return files._may_see(
        None,
        scope=SimpleNamespace(tenant_id=uuid4()),
        person_id=person,
        holds=rights.__contains__,
        record_id=uuid4(),
    )


def test_a_staff_members_papers_are_theirs_and_private_readers(monkeypatch) -> None:
    person, other = uuid4(), uuid4()
    about = frozenset({person})
    assert _see(monkeypatch, about, person, set())
    assert not _see(monkeypatch, about, other, {"projects.task.read"})
    assert _see(monkeypatch, about, other, {"people.private.read"})
    # a task that is about no member of staff stays as before
    assert _see(monkeypatch, None, other, {"projects.task.read"})


@pytest.mark.parametrize(
    ("said", "theirs"),
    [
        ({}, True),
        ({"assignee_id": uuid4()}, False),
        ({"starts_service": True}, False),
        # a project that is not about the person
        ({"project_id": uuid4()}, False),
    ],
)
def test_their_own_task_of_no_project_is_theirs_to_mark(
    monkeypatch, said: dict, theirs: bool
) -> None:
    from dotmac_projects import wiring

    person = uuid4()
    task = SimpleNamespace(
        **{
            "assignee_id": person,
            "project_id": None,
            "starts_service": False,
            "document": None,
        }
        | said
    )
    db = SimpleNamespace(get=lambda model, key: SimpleNamespace(about_id=uuid4()))
    monkeypatch.setattr(wiring, "object_session", lambda row: db)
    monkeypatch.setattr(wiring, "_finished_project", lambda locked, row: None)
    monkeypatch.setattr(wiring, "_unfinished", lambda locked, row: None)
    locked = SimpleNamespace(actor_id=str(person))

    assert (wiring._not_theirs_to_mark(locked, task) is None) is theirs
