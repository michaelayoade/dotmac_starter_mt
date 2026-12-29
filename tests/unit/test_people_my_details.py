"""A new person's own pages: what they give there, and what stays with staff."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel.datasets import OWN
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_payroll.actions import ACCOUNT_ACTIONS
from dotmac_payroll.records import PayAccount
from dotmac_people import own_details
from dotmac_people.manifest import module
from dotmac_people.models import Employee
from dotmac_people.records import (
    AttendanceCorrection,
    AttendanceDay,
    EmployeePrivate,
    LeaveMovement,
    LeaveRequest,
)


def _own(model):
    (said,) = (s for s in model.__kind__.shown if s.audience == OWN)
    return said


def test_my_details_takes_numbers_and_files_but_no_medical_notes() -> None:
    said = _own(EmployeePrivate)
    assert said.attaches and said.does == ("handbook_read", "add_details")
    assert "medical_secret_sealed" not in said.secrets
    assert not set(said.secrets) & set(said.fields)


def test_a_person_gives_their_account_and_never_approves_it() -> None:
    said = _own(PayAccount)
    assert said.account == "employee_ref"
    assert said.changes == ("account_name", "bank_code")
    assert said.secrets == ("number_secret_sealed",)
    assert said.actions == ()
    assert "number_approved_at" not in said.changes


def test_the_everyday_reports_name_fields_that_exist() -> None:
    found = [
        c.entry
        for c in module.contributions
        if c.point == REPORTS_POINT and c.entry.code.startswith("people.")
    ]
    tables = {
        "people.leave_request": LeaveRequest,
        "people.attendance_day": AttendanceDay,
        "people.employee": Employee,
        "people.leave_movement": LeaveMovement,
        "people.attendance_correction": AttendanceCorrection,
    }
    assert len(found) == 8
    for report in found:
        columns = tables[report.shape.dataset].__table__.c
        shape = report.shape
        named = (
            *shape.group_by,
            *shape.columns,
            *shape.filters,
            *(t.column for t in shape.totals),
        )
        assert all(name in columns for name in named)


def test_read_and_signed_only_what_the_page_showed() -> None:
    do = next(d for d in own_details.OWN_DO if d.code == "handbook_read")
    assert do.shows is own_details._to_read_shown
    first = SimpleNamespace(id="a", title="Leave", edition="1", body="Ten days.")
    later = SimpleNamespace(id="a", title="Leave", edition="1", body="Five days.")
    assert own_details._version_of(first) != own_details._version_of(later)


def test_an_account_approval_covers_what_was_shown() -> None:
    approve = next(a for a in ACCOUNT_ACTIONS if a.code == "approve_account")
    assert approve.covers is not None
