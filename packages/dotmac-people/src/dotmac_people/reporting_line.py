"""Who reports to whom, from the positions held today: the column "Reports to" on
the staff list, and on a person's page their manager and everybody under them,
each a step further in. Somebody who has left is not shown."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.queries import leader_to_ask, team_of
from dotmac_people.still_here import still_employed
from dotmac_people.work import day_of

READ: Final = "people.employee.read"
#: A chart longer than this is cut, and says so.
MOST: Final = 500


def _names(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> dict[UUID, str]:
    """Names of those among ``ids`` still employed."""
    if not ids:
        return {}
    rows = db.execute(
        sa.select(Employee.id, Employee.employee_name).where(
            Employee.tenant_id == tenant_id,
            Employee.id.in_(ids),
            still_employed(day_of(db, tenant_id)),
        )
    ).all()
    return {row[0]: row[1] for row in rows}


def _manager(db: Session, tenant_id: UUID, employee_id: UUID) -> UUID | None:
    found = leader_to_ask(db, tenant_id, employee_id, day_of(db, tenant_id))
    return None if found is None else found.employee_id


def _led_by(db: Session, tenant_id: UUID, employee_id: UUID) -> list[UUID]:
    """The staff ids of those this employee leads, by name."""
    person = db.scalar(
        sa.select(Employee.party_id).where(
            Employee.tenant_id == tenant_id, Employee.id == employee_id
        )
    )
    if person is None:
        return []
    return list(
        db.scalars(
            sa.select(Employee.id)
            .where(
                Employee.tenant_id == tenant_id,
                Employee.id.in_(team_of(person, day_of(db, tenant_id))),
            )
            .order_by(Employee.employee_name, Employee.id)
        )
    )


def below(db: Session, tenant_id: UUID, employee_id: UUID) -> list[tuple[int, UUID]]:
    """``(steps below, employee)`` of everybody under this person, each manager
    directly followed by their own people. Nobody is listed twice."""
    out: list[tuple[int, UUID]] = []
    seen = {employee_id}
    waiting: list[tuple[int, UUID]] = [(0, employee_id)]
    while waiting and len(out) <= MOST:
        depth, one = waiting.pop()
        if depth:
            out.append((depth, one))
        reports = _led_by(db, tenant_id, one)
        for report in reversed(reports):
            if report not in seen:
                seen.add(report)
                waiting.append((depth + 1, report))
    return out


def _lines(ctx: ListContext, record_id: str) -> list[str]:
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        return []
    manager = _manager(ctx.db, ctx.tenant_id, employee.id)
    under = below(ctx.db, ctx.tenant_id, employee.id)
    names = _names(
        ctx.db,
        ctx.tenant_id,
        [one for _, one in under] + ([manager] if manager else []),
    )
    said = [
        f"Reports to {names[manager]}"
        if manager in names
        else "Reports to nobody on the staff"
    ]
    said += [f"{'- ' * depth}{names[one]}" for depth, one in under if one in names]
    if len(under) > MOST:
        said.append("More people than are shown here.")
    return said


def _section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    said = _lines(ctx, record_id)
    return [
        Entry(str(number), ctx.now, "", line)
        for number, line in enumerate(said[offset : offset + limit], offset)
    ]


def _column(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    managers = {one: _manager(db, scope.tenant_id, one) for one in ids}
    names = _names(db, scope.tenant_id, [m for m in managers.values() if m])
    return {one: names[m] for one, m in managers.items() if m in names}


SECTION: Final = EntriesSection(
    "reporting_line",
    LocalizedText("people.section.reporting_line", "Reporting line"),
    _section,
    read=READ,
)
COLUMN: Final = computed("reports_to", "Reports to", _column, permission=READ)

__all__ = ["COLUMN", "MOST", "SECTION", "below"]
