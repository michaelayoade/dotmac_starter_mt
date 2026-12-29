"""Tasks of their own, template days and who sees a task. Not yet run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from dotmac_kernel.datasets import Viewer
from dotmac_projects import TaskCreate, TemplateTask, schedule_template
from dotmac_projects.conversation import TASK_ACTIONS, TASK_SECTIONS
from dotmac_projects.manifest import module
from dotmac_projects.records import own_tasks


def test_a_task_may_have_no_project() -> None:
    assert TaskCreate(project_id=None, title="Call back").project_id is None


def test_a_template_step_takes_its_days() -> None:
    start = datetime(2026, 1, 5, 12, tzinfo=UTC)
    planned = schedule_template(
        start, (TemplateTask("survey", "Survey", days=3, effort_hours=2),), ()
    )
    assert planned[0].due_at - planned[0].starts_at == timedelta(days=3)


def test_without_the_project_right_only_own_and_member_tasks_are_picked() -> None:
    me = uuid4()
    said = str(
        own_tasks(Viewer(person_id=me, holds=lambda _code: False, audience="staff"))
    )
    for table in ("project_task_assignees", "project_members", "projects"):
        assert table in said


def test_the_right_to_make_a_task_is_declared() -> None:
    assert "projects.task.change" in {spec.code for spec in module.permissions}


def test_a_task_has_comments_helpers_and_waiting_on_its_page() -> None:
    codes = {a.code for a in TASK_ACTIONS}
    assert {"comment", "add_helper", "remove_helper", "wait_for"} <= codes
    assert [s.key for s in TASK_SECTIONS] == ["about", "comments", "people"]
