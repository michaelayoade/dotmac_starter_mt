"""What staff see as their own: named columns only, and pay only once posted."""

from __future__ import annotations

from dotmac_kernel.datasets import OWN
from dotmac_payroll.records import Payslip
from dotmac_people.records import AttendanceDay, LeaveRequest


def _own(model: type) -> object:
    return next(s for s in model.__kind__.shown if s.audience == OWN)


def test_a_payslip_is_shown_only_once_its_run_is_posted() -> None:
    said = _own(Payslip)
    assert said.only == (("released", ("yes",)),)
    assert said.actions == ("pdf",) and not said.creates


def test_own_attendance_shows_no_position_and_no_remark() -> None:
    assert _own(AttendanceDay).fields == ("on_day", "came_at", "left_at", "status")
    assert "reason" not in _own(LeaveRequest).fields
