"""Job descriptions and competencies. A competency is held or not, with its
proof and end day: the program makes no level, score or count about anybody."""

from __future__ import annotations

from datetime import date
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from dotmac_people.models import Employee
from dotmac_people.records import (
    Competency,
    JobDescription,
    PersonCompetency,
    RoleCompetency,
)


@event.listens_for(JobDescription, "before_update")
def _as_read(mapper: Any, connection: Any, row: Any) -> None:
    """Text and edition are fixed once it has left draft, so what a person read
    is what stands."""
    state = sa.inspect(row)
    before = state.attrs.status.history
    was = (before.deleted or before.unchanged or [row.status])[0]
    if was == "draft":
        return
    for name in ("body", "edition"):
        if state.attrs[name].history.has_changes():
            raise ConflictError(
                "A published description is not rewritten: make a new edition.",
                code="blocked",
            )


def replace_earlier(db: Session, description: Any) -> None:
    """One published edition a job title."""
    for earlier in db.scalars(
        select(JobDescription).where(
            JobDescription.tenant_id == description.tenant_id,
            JobDescription.designation_id == description.designation_id,
            JobDescription.status == "published",
            JobDescription.id != description.id,
        )
    ):
        earlier.status = "replaced"
    db.flush()


def asked(db: Session, tenant_id: UUID, designation_id: UUID) -> list[Any]:
    """The competencies a job title asks, by name; for hiring and performance."""
    return list(
        db.scalars(
            select(Competency)
            .join(
                RoleCompetency,
                (RoleCompetency.tenant_id == Competency.tenant_id)
                & (RoleCompetency.competency_id == Competency.id),
            )
            .where(
                Competency.tenant_id == tenant_id,
                RoleCompetency.designation_id == designation_id,
                RoleCompetency.ended_on.is_(None),
            )
            .order_by(Competency.name)
        )
    )


def _held(db: Session, tenant_id: UUID, employee_id: UUID) -> list[Any]:
    return list(
        db.scalars(
            select(PersonCompetency).where(
                PersonCompetency.tenant_id == tenant_id,
                PersonCompetency.employee_id == employee_id,
            )
        )
    )


def said(rows: list[Any], today: date) -> str:
    """One competency of one person, in words."""
    standing = [
        row
        for row in rows
        if (row.ended_on is None or row.ended_on > today)
        and (row.ends_on is None or row.ends_on >= today)
    ]
    if not standing:
        return "ended" if rows else "not recorded"
    ends = [row.ends_on for row in standing]
    if None in ends:
        return "held"
    return f"held until {max(ends).isoformat()}"


def lines(
    db: Session, tenant_id: UUID, employee_id: UUID, today: date
) -> list[tuple[UUID, str]]:
    employee = db.get(Employee, employee_id)
    if (
        employee is None
        or employee.tenant_id != tenant_id
        or employee.designation_id is None
    ):
        return []
    held = _held(db, tenant_id, employee_id)
    return [
        (
            one.id,
            f"{one.name}: "
            + said([row for row in held if row.competency_id == one.id], today),
        )
        for one in asked(db, tenant_id, employee.designation_id)
    ]


def entries(
    ctx: ListContext, employee_id: UUID, *, limit: int, offset: int
) -> list[Entry]:
    found = lines(
        ctx.db, ctx.tenant_id, employee_id, company_day(ctx.db, ctx.tenant_id, ctx.now)
    )
    return [
        Entry(str(key), ctx.now, "", words)
        for key, words in found[offset : offset + limit]
    ]


def _of_employee(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    return entries(ctx, UUID(record_id), limit=limit, offset=offset)


SECTION_TITLE: Final = T("people.section.competencies", "Competencies for this role")
ON_STAFF: Final = EntriesSection(
    "competencies",
    SECTION_TITLE,
    _of_employee,
    read="people.person_competency.read",
)
