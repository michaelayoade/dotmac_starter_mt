"""The staff as a list another application of the company reads through the
integrator, so that somebody who leaves here loses access there. Name, work
e-mail, the department's name, whether they are employed, suspended or gone,
the day they joined and the last day. No pay, birth date, number, telephone or
reason. A job keeps it.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any, Final

from dotmac_kernel.display import company_zone
from dotmac_kernel.models import Party
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select

from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Department, Employee, StaffShare
from dotmac_people.settings import STAFF_SHARE_LEFT_DAYS

RESOURCE: Final = "staff"
READ_SCOPE: Final = "people.staff_share.read"
CONTACT_SCOPE: Final = "people.staff_share.contacts"
_FIELDS: Final = frozenset(
    {"name", "email", "department", "standing", "period", "last_day"}
)
#: What the job may change on a row that is there.
_KEPT: Final = ("name", "email", "department", "standing", "period", "last_day")
_LEFT: Final = frozenset(
    {EmployeeStatus.RESIGNED, EmployeeStatus.TERMINATED, EmployeeStatus.RETIRED}
)


def _said(row: Any) -> Mapping[str, Any]:
    return {
        "name": row.name,
        "email": row.email,
        "department": row.department,
        "standing": row.standing,
        "period": row.period.isoformat() if row.period else None,
        "last_day": row.last_day.isoformat() if row.last_day else None,
    }


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=StaffShare,
    scopes=ResourceScopes(read=READ_SCOPE, contact_read=CONTACT_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # somebody who left stays listed as left
    contact_fields=frozenset({"email"}),
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def standing_of(status: EmployeeStatus) -> str | None:
    """What the other application is told; ``None``: not yet employed."""
    if status == EmployeeStatus.DRAFT:
        return None
    if status in _LEFT:
        return "left"
    return "suspended" if status == EmployeeStatus.SUSPENDED else "employed"


def _last_day(row: Any, said: date | None, standing: str, today: date) -> date | None:
    if said is not None:
        return said
    if standing != "left":
        return None
    # gone with no day recorded: the day it was first seen as gone is over
    return getattr(row, "last_day", None) or today - timedelta(days=1)


def refresh(db: Any, tenant_id: Any) -> int:
    """Bring the list up to the staff records; how many are listed. Somebody who
    left long ago is not added, and one already listed loses name and e-mail
    after the set days."""
    today = datetime.now(company_zone(db, tenant_id)).date()
    days = int(resolve(db, STAFF_SHARE_LEFT_DAYS, tenant_id=tenant_id))
    kept_from = today - timedelta(days=days)
    found = db.execute(
        select(Employee, Party.display_name, Party.email, Department.name)
        .join(Party, Party.id == Employee.party_id)
        .outerjoin(
            Department,
            (Department.tenant_id == Employee.tenant_id)
            & (Department.id == Employee.department_id),
        )
        .where(Employee.tenant_id == tenant_id)
    ).all()
    listed = 0
    for employee, name, email, department in found:
        standing = standing_of(employee.status)
        if standing is None:
            continue
        row = db.get(StaffShare, employee.id)
        said = employee.date_of_leaving
        last_day = _last_day(row, said, standing, today)
        old = standing == "left" and last_day is not None and last_day < kept_from
        # never listed, and gone long ago or on no known day: the other side
        # is not told of them
        if row is None and standing == "left" and (old or said is None):
            continue
        listed += 1
        now = StaffShare(
            id=employee.id,
            tenant_id=tenant_id,
            name="" if old else name,
            email=None if old else email,
            department=None if old else department,
            standing=standing,
            period=employee.date_of_joining,
            last_day=last_day,
        )
        if row is None:
            db.add(now)
        # an unchanged row is not written, so the version stays
        elif any(getattr(row, n) != getattr(now, n) for n in _KEPT):
            db.merge(now)
    db.flush()
    return listed


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"staff": refresh(db, scope.tenant_id)})


__all__ = ["CONTACT_SCOPE", "DECLARATION", "READ_SCOPE", "RESOURCE", "router"]
