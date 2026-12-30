"""Composed beside the staff directory and learning: the certificates a person
holds, for "My work" and required courses, and the departments an announcement
may be for. The directory imports no learning."""

from __future__ import annotations

from datetime import date
from functools import partial
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.modules import ModuleManifest
from dotmac_people import (
    COURSES,
    CoursesDone,
    department_of,
    employed_in,
    open_departments,
)
from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from dotmac_learning.departments import DEPARTMENT_POINT
from dotmac_learning.models import Certificate, Course


def _certificates(
    db: Session, tenant_id: UUID, party_id: UUID
) -> list[tuple[str, str, date, date | None]]:
    rows = db.execute(
        select(Course.title, Course.slug, Certificate.issued_at, Certificate.expires_at)
        .join(
            Course,
            (Course.tenant_id == Certificate.tenant_id)
            & (Course.id == Certificate.course_id),
        )
        .where(Certificate.tenant_id == tenant_id, Certificate.person_id == party_id)
        .order_by(Certificate.issued_at.desc())
    )
    day = partial(company_day, db, tenant_id)
    return [(r[0], r[1], day(r[2]), day(r[3]) if r[3] else None) for r in rows]


class _Departments:
    """The staff directory's open departments, and who is employed in them."""

    def choices(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
        return open_departments(db, tenant_id)

    def members(
        self, db: Session, tenant_id: UUID, ids: tuple[UUID, ...]
    ) -> list[UUID]:
        return employed_in(db, tenant_id, ids)

    def theirs(self, person_id: UUID) -> Select[tuple[UUID | None]]:
        return department_of(person_id)


module = ModuleManifest(
    code="people_learning",
    version="0.1.0",
    joins=("people", "learning"),
    effects=("none",),
    contributions=(
        Contribution(COURSES, CoursesDone(code="learning", of=_certificates)),
        Contribution(DEPARTMENT_POINT, Partner("learning", _Departments())),
    ),
)

__all__ = ["module"]
