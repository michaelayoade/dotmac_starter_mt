"""Statuses the program moves by itself are steps it is declared to take, so the
status guard lets them through (not run)."""

from __future__ import annotations

import dotmac_work_orders.definitions  # noqa: F401  the visit's declaration
from dotmac_people.records import RotaShift
from dotmac_projects.definitions import _project_steps, _task_steps
from dotmac_work_orders.models import WorkOrder


def _followed(actions, code: str) -> tuple[str, ...]:
    return tuple({one.code: one for one in actions}[code].follows)


def test_a_list_taken_back_cancels_by_the_cancel_step() -> None:
    for declared in (_project_steps(), _task_steps()):
        assert "list_taken_back" in _followed(declared.actions, "cancel")


def test_a_dropped_shift_is_published_again_by_the_publish_step() -> None:
    actions = RotaShift.__kind__.lifecycle.actions
    assert _followed(actions, "publish") == ("ending_moved",)


def test_a_visit_handed_back_has_a_step_nobody_presses() -> None:
    steps = WorkOrder.__kind__.lifecycle.actions
    step = {a.code: a for a in steps}["back_to_planner"]
    assert step.job_only and tuple(step.follows) == ("installer_gone",)
    assert (tuple(step.from_states), step.to) == (("dispatched",), "scheduled")
