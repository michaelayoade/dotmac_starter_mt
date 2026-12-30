"""Whether a staff letter is still needed, and whom it is about: what the
register of issued papers asks before one is released (`Keeping`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import UUID

from dotmac_kernel.keeping_times import keeping_setting
from dotmac_kernel.settings_resolver import register_specs
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee
from dotmac_people.records import DisciplineCase
from dotmac_people.settings import DOMAIN

KEEP_STAFF_LETTERS_MONTHS: Final = keeping_setting(
    DOMAIN,
    "keep_staff_letters_months",
    "Staff letters of people who left",
    "Months from the day a letter was issued; 0 keeps it always.",
)
KEEP_CASE_LETTERS_MONTHS: Final = keeping_setting(
    DOMAIN,
    "keep_case_letters_months",
    "Discipline letters of closed cases",
    "Months from the day a letter was issued; 0 keeps it always.",
)
register_specs([KEEP_STAFF_LETTERS_MONTHS, KEEP_CASE_LETTERS_MONTHS])

_LEFT: Final = (
    EmployeeStatus.RESIGNED,
    EmployeeStatus.TERMINATED,
    EmployeeStatus.RETIRED,
)


# On purpose by status (D-1725): what keeps a leaver's records is not changed by
# the last-day rule.
def staff_needed(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    """All but the letters of people who have left (one not found is needed)."""
    left = db.scalars(
        select(Employee.id).where(
            Employee.tenant_id == tenant_id,
            Employee.id.in_(ids),
            Employee.status.in_([one.value for one in _LEFT]),
        )
    )
    return set(ids) - set(left)


def staff_about(
    db: Session, tenant_id: UUID, ids: Sequence[UUID]
) -> dict[UUID, frozenset[UUID]]:
    rows = db.execute(
        select(Employee.id, Employee.party_id).where(
            Employee.tenant_id == tenant_id, Employee.id.in_(ids)
        )
    )
    return {record: frozenset({party}) for record, party in rows}


def case_needed(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    closed = db.scalars(
        select(DisciplineCase.id).where(
            DisciplineCase.tenant_id == tenant_id,
            DisciplineCase.id.in_(ids),
            DisciplineCase.status == "closed",
        )
    )
    return set(ids) - set(closed)


def case_about(
    db: Session, tenant_id: UUID, ids: Sequence[UUID]
) -> dict[UUID, frozenset[UUID]]:
    rows = db.execute(
        select(DisciplineCase.id, Employee.party_id)
        .join(Employee, Employee.id == DisciplineCase.employee_id)
        .where(DisciplineCase.tenant_id == tenant_id, DisciplineCase.id.in_(ids))
    )
    return {record: frozenset({party}) for record, party in rows}


__all__ = [
    "KEEP_CASE_LETTERS_MONTHS",
    "KEEP_STAFF_LETTERS_MONTHS",
    "case_about",
    "case_needed",
    "staff_about",
    "staff_needed",
]
