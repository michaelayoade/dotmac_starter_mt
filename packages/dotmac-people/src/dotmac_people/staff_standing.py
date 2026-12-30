"""The one writer of ``employees.standing``: whether somebody works here, is
away, has left or has not started, as a word for people to read (D-1641).

It is worked out on the company's day from the status and the days, so it is
right again after a restore. Nothing decides by it. It follows apart from
closing somebody's access, which may fail and be tried again.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.dataset_query import computed
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.contracts import EmployeeStatus, Standing
from dotmac_people.models import Employee


def follow_standing(
    db: Session,
    tenant_id: UUID,
    on: date,
    employee_id: UUID | None = None,
    *,
    fresh: bool = False,
) -> int:
    """Write the word where it differs, for one person or for everybody; how many
    moved. The rows are locked before the word is worked out, so that nobody is
    written "works here" over a suspension made that moment; for everybody a
    row somebody else holds is left to them or to the next round.

    ``fresh``: just hired or taken on again, so no leave or suspension counts."""
    from dotmac_people.employed import away, left  # it imports the commands

    db.flush()
    query = select(Employee).where(Employee.tenant_id == tenant_id)
    if employee_id is not None:
        query = query.where(Employee.id == employee_id)
    rows = db.scalars(
        query.with_for_update(skip_locked=employee_id is None).execution_options(
            populate_existing=True
        )
    ).all()
    if not rows:
        return 0
    one = () if employee_id is None else (Employee.id == employee_id,)
    gone = set(db.scalars(left(db, tenant_id, on).where(*one)))
    off = set() if fresh else set(db.scalars(away(db, tenant_id, on).where(*one)))
    moved = 0
    for row in rows:
        if row.party_id in gone:
            word = Standing.HAS_LEFT
        elif row.status == EmployeeStatus.DRAFT or row.date_of_joining > on:
            word = Standing.NOT_STARTED
        elif (
            row.status in (EmployeeStatus.ON_LEAVE, EmployeeStatus.SUSPENDED)
            or row.party_id in off
        ):
            word = Standing.AWAY
        else:
            word = Standing.WORKS_HERE
        if row.standing != word:
            write_fields(Employee, row, {"standing": word})
            moved += 1
    db.flush()
    return moved


def _status(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    """The stored status in words, read here and not in SQL: the column is in no
    list, file, API or filter."""
    rows = db.execute(
        select(Employee.id, Employee.status).where(
            Employee.tenant_id == scope.tenant_id, Employee.id.in_(ids)
        )
    )
    return {key: str(said).replace("_", " ").capitalize() for key, said in rows}


#: "Status" for who may read suspensions; never sorted or filtered on.
STATUS_COLUMN: Final = computed(
    "employment_status", "Status", _status, permission="people.suspension.read"
)
