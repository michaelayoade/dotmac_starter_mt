"""This module's say on who heads a department, for whoever asks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from sqlalchemy.orm import Session

from dotmac_people.models import Department, Employee
from dotmac_people.service import resolve_department_head


class _Heads:
    def head(self, db: Session, tenant_id: UUID, department_id: UUID) -> UUID | None:
        """The person in the head's position today; None for a department that is
        gone or whose head's position nobody holds."""
        known = db.scalar(
            sa.select(Department.id).where(
                Department.tenant_id == tenant_id, Department.id == department_id
            )
        )
        if known is None:
            return None
        found = resolve_department_head(
            db,
            scope=TenantScope(tenant_id),
            department_id=department_id,
            as_of=company_day(db, tenant_id, datetime.now(UTC)),
        )
        if not found.employee_ids:
            return None
        return db.scalar(
            sa.select(Employee.party_id).where(
                Employee.tenant_id == tenant_id,
                Employee.id == found.employee_ids[0],
            )
        )


HEADS: Final = _Heads()

__all__ = ["HEADS"]
