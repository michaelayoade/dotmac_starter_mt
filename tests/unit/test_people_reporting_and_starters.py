"""The reporting line, the starter's own steps, and what takes evidence and can
be decided over ticked rows. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_people import manifest, records, reporting_line
from dotmac_performance import plans
from dotmac_projects import checklists


def test_the_chart_lists_each_persons_people_under_them_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    head, lead, one, two = (uuid4() for _ in range(4))
    under = {head: (lead, two), lead: (one, head), one: (), two: ()}

    def led_by(db: Any, tenant_id: UUID, employee_id: UUID) -> Any:
        return list(under[employee_id])

    # who one person leads is people's `team_of`, stood in for as a whole
    monkeypatch.setattr(reporting_line, "_led_by", led_by)
    found = reporting_line.below(None, uuid4(), head)  # type: ignore[arg-type]
    assert found == [(1, lead), (2, one), (1, two)]


def test_the_named_steps_are_the_starters(monkeypatch: pytest.MonkeyPatch) -> None:
    mine, other, joiner = uuid4(), uuid4(), uuid4()
    tasks = tuple(
        SimpleNamespace(template_task_id=key, assignee_id=None, given_because="rule")
        for key in (mine, other)
    )
    db = SimpleNamespace(scalars=lambda statement: [mine], flush=lambda: None)
    monkeypatch.setattr(checklists, "resolve", lambda *a, **k: "read_rules, ")
    checklists._give_joiner(db, uuid4(), joiner, tasks)  # type: ignore[arg-type]
    assert [task.assignee_id for task in tasks] == [joiner, None]


def test_with_no_step_named_nothing_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = SimpleNamespace(template_task_id=uuid4(), assignee_id=None)
    monkeypatch.setattr(checklists, "resolve", lambda *a, **k: "")
    checklists._give_joiner(None, uuid4(), uuid4(), (task,))  # type: ignore[arg-type]
    assert task.assignee_id is None


@pytest.mark.parametrize(
    "record",
    [
        records.Employee,
        records.Qualification,
        records.EmploymentContract,
        records.DisciplineCase,
        plans.ImprovementPlan,
    ],
)
def test_the_record_takes_its_papers(record: Any) -> None:
    assert record.__kind__.files is not None


def test_papers_on_the_staff_record_ask_the_private_right() -> None:
    held = next(r for r in manifest._RESOURCES if r.model is records.Employee)
    asked = held.file_rights(None, uuid4(), uuid4())  # type: ignore[arg-type]
    assert asked == ("people.private.read",)


def test_a_closed_matter_takes_no_more_evidence() -> None:
    assert "closed" not in records.DisciplineCase.__kind__.files
    assert "closed" not in plans.ImprovementPlan.__kind__.files


def test_leave_is_agreed_over_ticked_rows_and_refused_one_by_one() -> None:
    bulk = {
        action.code
        for action in records.LeaveRequest.__kind__.lifecycle.actions
        if action.bulk
    }
    assert bulk == {"approve"}
