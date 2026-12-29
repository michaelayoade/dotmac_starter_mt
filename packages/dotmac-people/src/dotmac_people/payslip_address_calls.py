"""Where a staff member's payslip goes, kept on the staff record: one shape to
read it and two writes. Who is written to and when is the sender's to decide."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people import link_tries, work
from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod


@dataclass(frozen=True, slots=True)
class PayslipStaff:
    employee_id: UUID
    person: UUID
    name: str
    joined: date
    #: The addresses are not printed: no log or error carries a private one.
    address: str = field(repr=False)
    since: datetime | None
    #: A new address that waits for their confirmation.
    waiting: str = field(repr=False)
    answered: str = field(repr=False)
    #: The payslip link is shut after wrong tries.
    link_shut: bool
    forgiven: int
    #: Ended and past the last day.
    over: bool
    #: Left once and was taken on again, with at least a day between.
    returned: bool = False


def _not_theirs() -> work.Refused:
    return work.Refused("This person is not on the staff.")


def payslip_staff(
    db: Session,
    tenant_id: UUID,
    *,
    employee_id: UUID | None = None,
    person: UUID | None = None,
) -> PayslipStaff | None:
    """By the staff id or the person, in this company only."""
    if employee_id is not None:
        employee = db.get(Employee, employee_id)
        if employee is None or employee.tenant_id != tenant_id:
            return None
    else:
        employee = db.scalar(
            select(Employee).where(
                Employee.tenant_id == tenant_id, Employee.party_id == person
            )
        )
        if employee is None:
            return None
    away = db.scalar(
        select(EmploymentPeriod.id)
        .where(
            EmploymentPeriod.tenant_id == tenant_id,
            EmploymentPeriod.employee_id == employee.id,
            EmploymentPeriod.closed_at.is_not(None),
            EmploymentPeriod.taken_back_at.is_(None),
            EmploymentPeriod.ended_on < employee.date_of_joining - timedelta(days=1),
        )
        .limit(1)
    )
    return PayslipStaff(
        employee_id=employee.id,
        person=employee.party_id,
        name=employee.employee_name or "",
        joined=employee.date_of_joining,
        address=employee.payslip_address or "",
        since=employee.payslip_address_since,
        waiting=employee.payslip_address_new or "",
        answered=employee.payslip_address_answered or "",
        link_shut=link_tries.shut(db, tenant_id, employee),
        forgiven=employee.payslip_link_forgiven,
        over=employee.status in work.ENDED
        and not work.works_here(employee, work.day_of(db, employee.tenant_id)),
        returned=away is not None,
    )


def write_payslip_address(
    db: Session,
    tenant_id: UUID,
    employee_id: UUID,
    *,
    address: str | None = None,
    since: datetime | None = None,
    waiting: str | None = None,
) -> None:
    """Only what is given is written; ``waiting=""`` clears the one that waits."""
    employee = db.get(Employee, employee_id)
    if employee is None or employee.tenant_id != tenant_id:
        raise _not_theirs()
    if address is not None:
        employee.payslip_address = address
    if since is not None:
        employee.payslip_address_since = since
    if waiting is not None:
        employee.payslip_address_new = waiting or None
    db.flush()


def write_payslip_address_answered(
    db: Session, tenant_id: UUID, employee_id: UUID, address: str
) -> None:
    """Under the record's lock."""
    employee = db.get(Employee, employee_id, with_for_update=True)
    if employee is None or employee.tenant_id != tenant_id:
        raise _not_theirs()
    employee.payslip_address_answered = address
    db.flush()


#: For whoever sends payslips; it asks no right.
payslip_address: Final = SimpleNamespace(
    read=payslip_staff,
    write=write_payslip_address,
    answered=write_payslip_address_answered,
)

__all__ = ["PayslipStaff", "payslip_address"]
