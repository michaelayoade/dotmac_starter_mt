"""A device's custody is written by a declared step (written new from the
rules, not run)."""

from __future__ import annotations

from dotmac_kernel.doctype import kind_of
from dotmac_network_control import definitions, desired
from dotmac_network_control.models import Custody, DeviceAccess

_MADE_BY_CODE = {
    "taken_off": (("ok",), "off_service"),
    "handed_back": (("off_service",), "ok"),
    "taken_back": (("off_service",), "clearing"),
    "reset_confirmed": (("clearing",), "ok"),
    "needs_a_look": (("clearing",), "to_look_at"),
}


def _actions() -> dict[str, object]:
    assert definitions  # declares the kind
    kind = kind_of(DeviceAccess.__table__)
    assert kind is not None
    return {one.code: one for one in kind.lifecycle.actions}


def test_each_move_made_in_code_is_a_step_for_the_job_only() -> None:
    declared = _actions()
    for code, (froms, to) in _MADE_BY_CODE.items():
        step = declared[code]
        assert (step.from_states, step.to) == (froms, to)
        assert step.job_only and step.follows == ("network_run",)


def test_every_status_a_device_can_go_to_has_its_step() -> None:
    assert set(desired._CUSTODY_STEPS) == {one.value for one in Custody}
