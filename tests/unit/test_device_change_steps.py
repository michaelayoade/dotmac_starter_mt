"""A change and a group of changes move by declared steps (written new from the
rules, not run)."""

from __future__ import annotations

import json
from uuid import uuid4

from dotmac_kernel.doctype import kind_of
from dotmac_network_control import definitions, desired, kinds, settings
from dotmac_network_control.models import (
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceRollout,
    DeviceSection,
)

from tests.unit.test_device_changes import (  # noqa: F401
    NOW,
    db,
    held,
    nobody_holds_back,
)

_OPEN = ("approval", "approved", "waiting", "unknown")
_MADE_BY_CODE = {
    "sent": (("approved",), "waiting"),
    "done": (("waiting", "unknown"), "done"),
    "refused": (("waiting", "unknown"), "refused"),
    "not_sent": (_OPEN, "not_sent"),
    "answer_lost": (("waiting",), "unknown"),
    "cancelled_by_system": (("approval", "approved", "unknown"), "cancelled"),
}


def _kind(model: type):
    assert definitions  # declares the kinds
    found = kind_of(model.__table__)  # type: ignore[attr-defined]
    assert found is not None
    return found


def test_each_move_made_in_code_is_a_step_for_the_job_only() -> None:
    declared = {one.code: one for one in _kind(DeviceChange).lifecycle.actions}
    for code, (froms, to) in _MADE_BY_CODE.items():
        step = declared[code]
        assert (step.from_states, step.to) == (froms, to)
        assert step.job_only and step.follows == ("network_run",)


def test_every_later_status_of_a_change_has_its_step() -> None:
    assert set(desired._CHANGE_STEPS) == {one.value for one in ChangeStatus} - {
        "approval",
        # by a person's Approve, or at the start: by nothing else
        "approved",
    }
    assert set(desired._CHANGE_STEPS.values()) == set(_MADE_BY_CODE)


def test_a_change_may_be_planned_already_approved() -> None:
    assert _kind(DeviceChange).lifecycle.may_start == ("approved",)


def test_a_logins_change_is_planned_approved_with_approval_on(
    db,  # noqa: F811
    held,  # noqa: F811
) -> None:
    held[settings.NEEDS_APPROVAL.key] = True
    tenant = uuid4()
    access = DeviceAccess(
        tenant_id=tenant,
        device_ref="login-1",
        device_type=kinds.codes("sign_in")[0],
        connection="sign-in",
        custody=Custody.OK,
    )
    db.add(access)
    db.flush()
    wanted = {
        "login_id": "login-1",
        "username": "kit",
        "secret_version": 1,
        "on": False,
        "end_session": False,
        "decision_ref": "decision-1",
    }
    section = DeviceSection(
        tenant_id=tenant,
        access_id=access.id,
        section=desired.LOGIN,
        writer="network_control",
        wanted=json.dumps(wanted),
        wanted_by="person-1",
        wanted_at=NOW,
        seen="{}",
        seen_at=NOW,
    )
    db.add(section)
    db.flush()
    change = desired.plan_change(
        db, tenant_id=tenant, section_id=section.id, requested_by="p", now=NOW
    )
    assert db.get(DeviceChange, change).state is ChangeStatus.APPROVED


def test_the_system_stops_a_group_by_its_own_step() -> None:
    declared = {one.code: one for one in _kind(DeviceRollout).lifecycle.actions}
    step = declared["stopped_by_system"]
    assert (step.from_states, step.to, step.job_only) == (
        ("running",),
        "stopped",
        True,
    )
