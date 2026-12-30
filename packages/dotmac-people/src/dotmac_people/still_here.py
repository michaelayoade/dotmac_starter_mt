"""Who is still employed on a day. Somebody under notice is, until the last
working day is over: what a person needs or owes while employed goes by this one
rule, never by the status alone, which changes the day an ending is ordered
(D-1725). An access closed early ("Close access now") ends it at once."""

from __future__ import annotations

from datetime import date
from typing import Any

import sqlalchemy as sa

from dotmac_people import work
from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod


def closed_now() -> Any:
    """Of a staff record: the access of this ending has been closed."""
    return sa.exists().where(
        EmploymentPeriod.employee_id == Employee.id,
        EmploymentPeriod.ended_on == Employee.date_of_leaving,
        EmploymentPeriod.closed_at.is_not(None),
        EmploymentPeriod.taken_back_at.is_(None),
    )


def still_employed(day: date) -> Any:
    """For a query on staff records: not ended, or the last working day has not
    passed by ``day`` and the access is not closed."""
    return sa.or_(
        Employee.status.notin_(work.ENDED),
        sa.and_(
            Employee.date_of_leaving >= day,
            Employee.date_of_leaving >= Employee.date_of_joining,
            ~closed_now(),
        ),
    )


def is_gone(db: Any, employee: Employee) -> bool:
    """The same of one record, today by the company's day. Who has no ending is
    answered without asking the day or the database."""
    if employee.status not in work.ENDED:
        return False
    found = sa.select(Employee.id).where(
        Employee.id == employee.id,
        still_employed(work.day_of(db, employee.tenant_id)),
    )
    return db.scalar(found) is None
