"""Staff are shown by name. Party owns the name; the copy on the staff row is
written here and nowhere else: when the row is made, and when Party changes it.
The daily job repairs a change made past the ORM."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.models import Party
from sqlalchemy import event

from dotmac_people.models import Employee


@event.listens_for(Employee, "before_insert")
def _named(mapper: Any, connection: Any, row: Employee) -> None:
    found = connection.scalar(
        sa.select(Party.display_name).where(
            Party.tenant_id == row.tenant_id, Party.id == row.party_id
        )
    )
    row.employee_name = found[:200] if found else None


@event.listens_for(Party, "after_update", propagate=True)
def _renamed(mapper: Any, connection: Any, party: Party) -> None:
    if not sa.inspect(party).attrs.display_name.history.has_changes():
        return
    connection.execute(
        sa.update(Employee)
        .where(Employee.tenant_id == party.tenant_id, Employee.party_id == party.id)
        .values(employee_name=(party.display_name or "")[:200])
    )


def repair(db: Any, tenant_id: Any) -> None:
    held = (
        sa.select(sa.func.substr(Party.display_name, 1, 200))
        .where(Party.tenant_id == Employee.tenant_id, Party.id == Employee.party_id)
        .scalar_subquery()
    )
    db.execute(
        sa.update(Employee)
        .where(
            Employee.tenant_id == tenant_id,
            Employee.employee_name.is_distinct_from(held),
        )
        .values(employee_name=held)
        .execution_options(synchronize_session=False)
    )
