"""Who has left for good: an employment ended and then closed, the one final
step of leaving, and not taken up again. Somebody switched off for a while, on
leave or suspended has not."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod
from dotmac_people.work import ENDED


def left_for_good(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> set[UUID]:
    """Which of these parties have left."""
    return set(
        db.scalars(
            select(Employee.party_id)
            .join(
                EmploymentPeriod,
                (EmploymentPeriod.employee_id == Employee.id)
                & (EmploymentPeriod.ended_on == Employee.date_of_leaving),
            )
            .where(
                Employee.tenant_id == tenant_id,
                EmploymentPeriod.tenant_id == tenant_id,
                Employee.party_id.in_(ids),
                Employee.status.in_(ENDED),
                EmploymentPeriod.closed_at.is_not(None),
            )
        )
    )
