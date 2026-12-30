"""D-1459: staff status follows the employment facts. Written new, not run."""

from __future__ import annotations

from dataclasses import fields

import pytest
from dotmac_kernel.audit_record import (
    StatusByAction,
    _born,
    _moved,
    _steps_by_action,
    status_judged,
)
from dotmac_kernel.doctype import kind_of
from dotmac_people import records  # noqa: F401 -- installs the directory declarations
from dotmac_people.contracts import CreateEmployee, EmployeeStatus
from dotmac_people.models import Employee
from sqlalchemy import inspect

_TABLE = Employee.__table__
_STATUS = _TABLE.c.status
_MOVES = {
    "ACTIVE": ("ON_LEAVE", "SUSPENDED", "RESIGNED", "TERMINATED", "RETIRED"),
    "ON_LEAVE": ("ACTIVE", "SUSPENDED", "RESIGNED", "TERMINATED", "RETIRED"),
    "SUSPENDED": ("ACTIVE", "RESIGNED", "TERMINATED", "RETIRED"),
    "RESIGNED": ("ACTIVE", "ON_LEAVE", "SUSPENDED"),
    "TERMINATED": ("ACTIVE", "ON_LEAVE", "SUSPENDED"),
    "RETIRED": ("ACTIVE", "ON_LEAVE", "SUSPENDED"),
}


def test_status_is_no_hiring_argument_and_defaults_to_active() -> None:
    assert "status" not in {field.name for field in fields(CreateEmployee)}
    assert _STATUS.default.arg == EmployeeStatus.ACTIVE
    assert _STATUS.server_default.arg == "ACTIVE"


def test_status_has_no_button_and_keeps_running_work() -> None:
    said = kind_of(_TABLE)
    assert said is not None
    assert not said.lifecycle.actions
    assert dict(said.lifecycle.moves) == _MOVES
    assert said.lifecycle.running == ("ACTIVE", "ON_LEAVE", "SUSPENDED")
    assert dict(said.lifecycle.movers) == {
        "ACTIVE": (
            "dotmac_people.service:take_on",
            "dotmac_people.work:follow_leave",
            "dotmac_people.work:follow_suspension",
            "dotmac_people.work:lift_suspension",
            "dotmac_people.ending:_as_before",
        ),
        "ON_LEAVE": (
            "dotmac_people.work:follow_leave",
            "dotmac_people.ending:_as_before",
        ),
        "SUSPENDED": (
            "dotmac_people.work:follow_suspension",
            "dotmac_people.ending:_as_before",
        ),
        "RESIGNED": ("dotmac_people.work:end_employment",),
        "TERMINATED": ("dotmac_people.work:end_employment",),
        "RETIRED": ("dotmac_people.work:end_employment",),
    }


@pytest.mark.parametrize("status", [None, *EmployeeStatus])
def test_only_active_birth_is_admitted(status: EmployeeStatus | None) -> None:
    row = Employee() if status is None else Employee(status=status)
    assert status_judged(_TABLE)
    with _steps_by_action([_TABLE], [_TABLE]):
        if status in (None, EmployeeStatus.ACTIVE):
            _born(_TABLE, row.__mapper__, inspect(row))
        else:
            with pytest.raises(StatusByAction):
                _born(_TABLE, row.__mapper__, inspect(row))


@pytest.mark.parametrize("was", EmployeeStatus)
@pytest.mark.parametrize("now", EmployeeStatus)
def test_only_declared_status_moves_pass_even_in_an_open_command(
    was: EmployeeStatus, now: EmployeeStatus
) -> None:
    with _steps_by_action([_TABLE], [_TABLE]):
        if was == now or now in _MOVES.get(was, ()):
            _moved(_TABLE, _STATUS, was, now)
        else:
            with pytest.raises(StatusByAction):
                _moved(_TABLE, _STATUS, was, now)
