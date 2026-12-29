"""For an app with People: a queue may name a department. Only this file knows
People; the app calls `install` where both are composed."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import company_day
from dotmac_kernel.modules import ModuleManifest
from dotmac_people import open_departments, staff_seen
from sqlalchemy.orm import Session

from dotmac_inbox_operations.screens.members import install_department_port


class _Departments:
    def choices(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
        return open_departments(db, tenant_id)

    def of_person(self, db: Session, tenant_id: UUID, person: UUID) -> UUID | None:
        """Somebody whose last day has passed is in none."""
        seen = staff_seen(tenant_id).subquery()
        return db.scalar(
            sa.select(seen.c.department_id).where(
                seen.c.person_id == person,
                seen.c.last_day.is_(None)
                | (seen.c.last_day >= company_day(db, tenant_id, datetime.now(UTC))),
            )
        )


def install() -> None:
    install_department_port(_Departments())


#: Composed only where the queues, the inbox and People are there; `install` wires it.
module = ModuleManifest(
    code="inbox_operations_departments",
    version="0.1.0",
    joins=("inbox_operations", "people", "inbox"),
    effects=("none",),
)

__all__ = ["install", "module"]
