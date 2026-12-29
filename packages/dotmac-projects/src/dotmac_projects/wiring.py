"""The declared actions as commands, and the task a rule may make."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.automation_port import About, Effect, EffectField, offer_effect
from dotmac_kernel.commands import Locked
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_actions import Act, Step, actions_of
from sqlalchemy.orm import object_session

from dotmac_projects.definitions import (
    OWN_ACCEPTED,
    PROJECT_CHANGE,
    TASK_CHANGE,
    JobPaper,
    Milestone,
    TimeEntry,
)
from dotmac_projects.finishing import (
    WAITS,
    finished_project,
    say_installed,
    unfinished,
    waits_for_another,
)
from dotmac_projects.manifest import module
from dotmac_projects.models import Project, ProjectTask
from dotmac_projects.records import make_task
from dotmac_projects.steps import document_missing
from dotmac_projects.time_billing import on_a_draft


def _finished(locked: Locked, record: object, value: Act, now: datetime) -> list[Any]:
    record.completed_at = now  # type: ignore[attr-defined]
    return []


def _reached(locked: Locked, record: Milestone, value: Act, now: datetime) -> list[Any]:
    record.reached_on = value.values.get("reached_on") or company_day(
        object_session(record), record.tenant_id, now
    )
    return []


def _reopened(locked: Locked, record: object, value: Act, now: datetime) -> list[Any]:
    record.completed_at = None  # type: ignore[attr-defined]
    return []


def _unreached(
    locked: Locked, record: Milestone, value: Act, now: datetime
) -> list[Any]:
    record.reached_on = None
    return []


def _finished_project(locked: Locked, task: ProjectTask) -> str | None:
    db = object_session(task)
    assert db is not None
    return finished_project(db, task)


def _done(locked: Locked, task: ProjectTask, value: Act, now: datetime) -> list[Any]:
    task.completed_at = now
    db = object_session(task)
    assert db is not None
    say_installed(db, task)
    return []


def _waiting(locked: Locked, task: ProjectTask) -> str | None:
    """A task starts only after every task it waits for."""
    db = object_session(task)
    assert db is not None
    return WAITS if waits_for_another(db, task) else None


def _unfinished(locked: Locked, task: ProjectTask) -> str | None:
    db = object_session(task)
    assert db is not None
    return unfinished(db, task)


def _nothing_to_hand_in(locked: Locked, task: ProjectTask) -> str | None:
    db = object_session(task)
    assert db is not None
    if not task.document:
        return "Nothing to hand in."
    return document_missing(db, task)


_NOT_THEIRS: Final = "Somebody else marks this done."


def _not_theirs_to_mark(locked: Locked, task: ProjectTask) -> str | None:
    """Only the presser's own task, of no project or of a list about them, and
    only where there is nothing to prove: a document is checked, a service start
    is somebody else's."""
    db = object_session(task)
    assert db is not None
    if str(task.assignee_id) != locked.actor_id or task.starts_service:
        return _NOT_THEIRS
    if task.project_id:
        project = db.get(Project, task.project_id)
        if project is None or project.about_id != task.assignee_id:
            return _NOT_THEIRS
    if task.document:
        return "Hand it in: it is checked first."
    return _finished_project(locked, task) or _unfinished(locked, task)


def _handed(locked: Locked, task: ProjectTask, value: Act, now: datetime) -> list[Any]:
    task.sent_back_because = None
    return []


def _sent_back(
    locked: Locked, task: ProjectTask, value: Act, now: datetime
) -> list[Any]:
    why = str(value.values.get("sent_back_because") or "").strip()
    if not why:
        raise ConflictError("Say why it goes back.", code="blocked")
    task.sent_back_because = why[:400]
    return []


actions_of(
    Project,
    module=module,
    steps={"complete": Step(rule=_finished), "reopen": Step(rule=_reopened)},
)
actions_of(
    ProjectTask,
    module=module,
    steps={
        "start": Step(blocked=_waiting),
        "done": Step(rule=_done, blocked=_unfinished),
        "hand_in": Step(rule=_handed, blocked=_nothing_to_hand_in),
        "own_done": Step(rule=_done, blocked=_not_theirs_to_mark),
        "send_back": Step(rule=_sent_back),
        "reopen": Step(rule=_reopened, blocked=_finished_project),
    },
)


actions_of(
    Milestone,
    module=module,
    steps={"achieve": Step(rule=_reached), "reopen": Step(rule=_unreached)},
)


def _own_paper(locked: Locked, paper: JobPaper) -> str | None:
    """Who handed a paper in doesn't accept it while somebody else can."""
    if paper.handed_in_by is None or str(paper.handed_in_by) != locked.actor_id:
        return None
    db = object_session(paper)
    assert db is not None
    others = holders(db, paper.tenant_id, PROJECT_CHANGE)
    if any(str(one.id) != locked.actor_id for one in others):
        return "You handed it in: somebody else accepts it."
    return None


def _accepted(locked: Locked, paper: JobPaper, value: Act, now: datetime) -> list[Any]:
    if paper.handed_in_by is not None and str(paper.handed_in_by) == locked.actor_id:
        db = object_session(paper)
        assert db is not None
        write_audit_event(
            db,
            tenant_id=paper.tenant_id,
            actor_type="user",
            actor_id=locked.actor_id,
            action=OWN_ACCEPTED,
            entity_type=JobPaper.__kind__.code,
            entity_id=str(paper.id),
            occurred_at=now,
        )
    return []


actions_of(
    JobPaper,
    module=module,
    steps={"accept": Step(rule=_accepted, blocked=_own_paper)},
)


def _billed(locked: Locked, entry: TimeEntry) -> str | None:
    """Hours that are on an invoice draft, or marked, are not sent back."""
    db = object_session(entry)
    assert db is not None
    held = {entry.billed_line_id} if entry.billed_line_id else set()
    if on_a_draft(db, entry.tenant_id, held):
        return "These hours are on an invoice draft."
    if entry.closed_note is not None:
        return "These hours are marked billed elsewhere or not billed."
    return None


actions_of(
    TimeEntry,
    module=module,
    steps={
        "approve": Step(person_only=True),
        "send_back": Step(person_only=True, blocked=_billed),
    },
)


def _open_task(
    ctx: ListContext, about: About, values: Mapping[str, str], key: str
) -> str:
    title = f"{values.get('title', '')}: {about.title}".strip(": ")
    make_task(
        ctx,
        uuid4(),
        {
            "title": title[:200],
            "description": values.get("description") or None,
            "assignee_id": UUID(values["person"]) if values.get("person") else None,
        },
    )
    return "Task made."


offer_effect(
    Effect(
        code="task",
        label="Make a task",
        right=TASK_CHANGE,
        fields=(
            EffectField("title", "Title"),
            EffectField("description", "Description", kind="long", required=False),
            EffectField("person", "For", kind="person", required=False),
        ),
        run=_open_task,
    )
)

__all__: list[str] = []
