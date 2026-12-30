"""Composed beside the staff directory and the workforce: approved leave makes a
worker unavailable, and cancelled leave takes that back. With courses composed
too and switched on, a finished training's certificate gives the skill."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, active_contributions
from dotmac_kernel.display import company_day, company_zone
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve
from dotmac_workforce.contracts import CertifyWorkerSkill, RecordAvailability
from dotmac_workforce.models import WorkerSkill, WorkforceSkill
from dotmac_workforce.service import (
    certify_worker_skill,
    record_availability,
    record_unavailability,
    withdraw_availability,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_people.leaving import (
    COURSES,
    HOURLY_WORK,
    LEAVE_ROADS,
    ROTA_ROADS,
    CoursesDone,
    HourlyWork,
    LeaveRoad,
    RotaRoad,
)
from dotmac_people.models import Employee
from dotmac_people.settings import TRAINING_LEVEL, TRAINING_SKILLS
from dotmac_people.still_here import still_employed


def _away(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    first: date,
    last: date,
    source: str,
) -> None:
    record_unavailability(
        db,
        scope=TenantScope(tenant_id),
        command=RecordAvailability(
            worker_reference=str(person),
            starts_at=datetime.combine(first, time(), company_zone(db, tenant_id)),
            ends_at=datetime.combine(
                last + timedelta(days=1), time(), company_zone(db, tenant_id)
            ),
            available=False,
            source_reference=source,
        ),
    )


def _back(db: Session, tenant_id: UUID, source: str) -> None:
    withdraw_availability(db, scope=TenantScope(tenant_id), source_reference=source)


def _planned(
    db: Session,
    tenant_id: UUID,
    person: UUID,
    starts_at: datetime,
    ends_at: datetime,
    source: str,
) -> None:
    record_availability(
        db,
        scope=TenantScope(tenant_id),
        command=RecordAvailability(
            worker_reference=str(person),
            starts_at=starts_at,
            ends_at=ends_at,
            available=True,
            source_reference=source,
        ),
    )


def _give(
    db: Session,
    tenant_id: UUID,
    worker: str,
    skill_id: UUID,
    level: int,
    issued: date,
    expires: date | None,
) -> None:
    """A skill held already is left as it is, also one a person ended, unless a
    newer certificate carries it past the end."""
    checked = datetime.combine(issued, time(), company_zone(db, tenant_id))
    held = db.scalar(
        select(WorkerSkill).where(
            WorkerSkill.tenant_id == tenant_id,
            WorkerSkill.worker_reference == worker,
            WorkerSkill.skill_id == skill_id,
        )
    )
    if held is None:
        made = certify_worker_skill(
            db,
            scope=TenantScope(tenant_id),
            command=CertifyWorkerSkill(worker, skill_id, level, checked),
        )
        made.ended_on = expires
    elif (
        held.ended_on is not None
        and issued > company_day(db, tenant_id, held.verified_at)
        and (expires is None or expires > held.ended_on)
    ):
        held.ended_on, held.verified_at = expires, checked
    db.flush()


def skills_from_training(db: Session, tenant_id: UUID, now: datetime) -> None:
    """The skill whose code is the course's short name, for everybody on the
    staff who holds its certificate and it has not run out."""
    if not resolve(db, TRAINING_SKILLS, tenant_id=tenant_id):
        return
    sources = [
        one for one in active_contributions(COURSES) if isinstance(one, CoursesDone)
    ]
    if not sources:
        return
    today = company_day(db, tenant_id, now)
    skills = {
        skill.code: skill.id
        for skill in db.scalars(
            select(WorkforceSkill).where(
                WorkforceSkill.tenant_id == tenant_id,
                or_(WorkforceSkill.ended_on.is_(None), WorkforceSkill.ended_on > today),
            )
        )
    }
    if not skills:
        return
    level = resolve(db, TRAINING_LEVEL, tenant_id=tenant_id)
    staff = db.scalars(
        select(Employee.party_id).where(
            Employee.tenant_id == tenant_id, still_employed(today)
        )
    ).all()
    for person in staff:
        for source in sources:
            for _title, course, issued, expires in source.of(db, tenant_id, person):
                skill_id = skills.get(course)
                if skill_id is None or (expires is not None and expires <= today):
                    continue
                _give(db, tenant_id, str(person), skill_id, level, issued, expires)


module = ModuleManifest(
    code="people_workforce",
    version="0.1.0",
    joins=("people", "workforce"),
    effects=("none",),
    contributions=(
        Contribution(LEAVE_ROADS, LeaveRoad(code="workforce", away=_away, back=_back)),
        Contribution(
            ROTA_ROADS, RotaRoad(code="workforce", planned=_planned, dropped=_back)
        ),
        Contribution(HOURLY_WORK, HourlyWork("training_skills", skills_from_training)),
    ),
)

__all__ = ["module"]
