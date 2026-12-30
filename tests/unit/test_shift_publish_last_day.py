"""Publishing a shift says that an employment ends only to whoever may read the
last day (D-1731). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_people import planning
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee
from dotmac_people.records import LeaveRequest, LeaveStatus, RotaShift
from sqlalchemy.orm import Session

from tests.unit import test_people_leave as leave

db = leave.db
#: A Wednesday.
WED = date(2030, 3, 6)
ENDS = "Their employment ends before this shift."
NOT_THERE = "They don't work that day."


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The rights asked for; the publisher holds none until a case says so."""
    codes: list[str] = []
    monkeypatch.setattr(planning, "company_zone", lambda *_: UTC)
    monkeypatch.setattr(planning, "publish_shift", lambda db, shift: None)
    _holds(monkeypatch, codes, False)
    return codes


def _holds(monkeypatch: pytest.MonkeyPatch, codes: list[str], does: bool) -> None:
    def answer(db: Session, *, tenant: object, party: object, code: str) -> bool:
        codes.append(code)
        return does

    monkeypatch.setattr(planning, "authorize_party", answer)


def _planned(db: Session) -> tuple[Employee, RotaShift, leave.LeaveType]:
    tenant = leave._tenant(db)
    person, kind = leave._staff(db, tenant)
    starts = datetime(WED.year, WED.month, WED.day, 12, tzinfo=UTC)
    shift = RotaShift(
        tenant_id=tenant.id,
        employee_id=person.id,
        starts_at=starts,
        ends_at=starts + timedelta(hours=4),
    )
    db.add(shift)
    db.flush()
    return person, shift, kind


def _leaving(db: Session, person: Employee, last: date) -> None:
    person.status = EmployeeStatus.RESIGNED
    person.date_of_leaving = last
    db.flush()


def _refusal(db: Session, shift: RotaShift, actor: object) -> str:
    with pytest.raises(ConflictError) as refused:
        planning._publish(db, shift, None, actor)
    return str(refused.value)


def test_without_the_right_nothing_is_said_of_a_leaving(
    db: Session, asked: list[str]
) -> None:
    person, shift, _ = _planned(db)
    _leaving(db, person, WED - timedelta(days=1))
    # somebody at work who publishes, and a rule that is nobody
    for actor in (person.party_id, uuid4()):
        said = _refusal(db, shift, actor)
        assert NOT_THERE in said and "employment" not in said
    assert asked == ["people.last_day.read"]
    assert not shift.was_published


def test_with_the_right_the_end_of_the_employment_is_said(
    db: Session, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    person, shift, _ = _planned(db)
    _leaving(db, person, WED - timedelta(days=1))
    _holds(monkeypatch, asked, True)
    assert ENDS in _refusal(db, shift, person.party_id)


def test_leave_reads_the_same_as_a_leaving(
    db: Session, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    person, shift, kind = _planned(db)
    _holds(monkeypatch, asked, True)
    db.add(
        LeaveRequest(
            tenant_id=shift.tenant_id,
            employee_id=person.id,
            leave_type_id=kind.id,
            from_day=WED,
            until_day=WED,
            days=Decimal(1),
            status=LeaveStatus.APPROVED,
            half_day=False,
        )
    )
    db.flush()
    assert NOT_THERE in _refusal(db, shift, person.party_id)


def test_notice_alone_keeps_nobody_off_a_shift(db: Session, asked: list[str]) -> None:
    person, shift, _ = _planned(db)
    _leaving(db, person, WED)
    planning._publish(db, shift, None, uuid4())
    assert shift.was_published
    assert asked == []
