"""Was a person our employee on a given day: what a payer of outside work asks,
so that our own people are never billed."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_people.models import Employee, EmployeeStatus


class EmployedOn:
    """``payables.own_staff``."""

    def employed_on(
        self, db: Session, tenant_id: UUID, party_id: UUID, day: date
    ) -> bool:
        found = db.scalar(
            select(Employee.id).where(
                Employee.tenant_id == tenant_id,
                Employee.party_id == party_id,
                Employee.status != EmployeeStatus.DRAFT,
                Employee.date_of_joining <= day,
                or_(
                    Employee.date_of_leaving.is_(None), Employee.date_of_leaving >= day
                ),
            )
        )
        return found is not None


class StaffById:
    """``expenses.staff``: whom our own staff id names, as another application
    was told it (``people.staff_share``)."""

    def party_of(self, db: Session, tenant_id: UUID, staff_id: str) -> UUID | None:
        try:
            wanted = UUID(staff_id)
        except ValueError:
            return None
        return db.scalar(
            select(Employee.party_id).where(
                Employee.tenant_id == tenant_id,
                Employee.id == wanted,
                Employee.status != EmployeeStatus.DRAFT,
            )
        )


__all__ = ["EmployedOn", "StaffById"]
