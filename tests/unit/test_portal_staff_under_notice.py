"""Our own technician keeps the installer portal through the last working day,
and can still be shut out at once (D-1721). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.employed import at_work
from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod, Ending, Suspension
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.example import portal
from tests.unit import test_people_leave as leave

db = leave.db
#: The last working day.
LAST = date(2030, 3, 6)


def _lets(db: Session, employee: Employee, day: date) -> bool:
    asked = exists().where(Employee.party_id == employee.party_id, *at_work(day))
    return bool(db.scalar(select(asked)))


def _leaving(db: Session) -> Employee:
    tenant = leave._tenant(db)
    employee, _ = leave._staff(db, tenant)
    employee.status = EmployeeStatus.RESIGNED
    employee.date_of_leaving = LAST
    db.flush()
    return employee


def _period(db: Session, employee: Employee, closed: datetime | None) -> None:
    db.add(
        EmploymentPeriod(
            tenant_id=employee.tenant_id,
            employee_id=employee.id,
            started_on=employee.date_of_joining,
            ended_on=LAST,
            how=Ending.RESIGNED,
            reason="made up",
            ordered_by=uuid4(),
            closed_at=closed,
        )
    )
    db.flush()


def test_through_the_last_day_and_not_after(db: Session) -> None:
    employee = _leaving(db)
    _period(db, employee, None)
    assert _lets(db, employee, LAST - timedelta(days=20))
    assert _lets(db, employee, LAST)
    assert not _lets(db, employee, LAST + timedelta(days=1))


def test_close_access_now_shuts_on_the_day_itself(db: Session) -> None:
    employee = _leaving(db)
    _period(db, employee, datetime.now(UTC))
    assert not _lets(db, employee, LAST)


@pytest.mark.parametrize("lifted", [False, True])
def test_a_suspension_shuts_during_notice(db: Session, lifted: bool) -> None:
    employee = _leaving(db)
    db.add(
        Suspension(
            tenant_id=employee.tenant_id,
            employee_id=employee.id,
            from_day=LAST - timedelta(days=9),
            until_day=None,
            with_pay=True,
            explanation="made up",
            never_held=lifted,
        )
    )
    db.flush()
    assert _lets(db, employee, LAST - timedelta(days=1)) is lifted


def test_the_portal_asks_by_that_rule() -> None:
    sql = str(portal._does_work(uuid4(), LAST))
    assert "employment_periods" in sql and "suspensions" in sql
