"""Caller-transaction announcements with optional product notification fanout."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.dataset_query import for_company
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from . import departments
from .announcement_contracts import (
    AnnouncementFact,
    AnnouncementFanout,
    CreateAnnouncementCommand,
    DeleteAnnouncementCommand,
)
from .attempt_contracts import AttemptAuditContext
from .delivery_models import Announcement, AnnouncementDepartment
from .participation_models import Enrollment
from .results import _transaction, _unchanged

logger = logging.getLogger(__name__)


def _fact(announcement: Announcement) -> AnnouncementFact:
    return AnnouncementFact(
        id=announcement.id,
        tenant_id=announcement.tenant_id,
        cohort_id=announcement.cohort_id,
        author_person_id=announcement.author_person_id,
        title=announcement.title,
        body_md=announcement.body_md,
        body_html=announcement.body_html,
        created_at=announcement.created_at,
        updated_at=announcement.updated_at,
    )


def create(
    db: Session,
    command: CreateAnnouncementCommand,
    *,
    audit_context: AttemptAuditContext,
    fanout: AnnouncementFanout,
) -> AnnouncementFact:
    """Flush the announcement, isolate fanout failure, then require Kernel audit.

    The product supplies rendered HTML and trusted audit attribution. Required
    failures propagate; the caller owns the transaction and any rollback.
    """
    boundary = _transaction(db)
    if audit_context.tenant_id != command.tenant_id:
        raise ValueError("Audit context tenant scope does not match the command.")
    ann = Announcement(
        tenant_id=command.tenant_id,
        cohort_id=command.cohort_id,
        author_person_id=command.author_person_id,
        title=command.title,
        body_md=command.body_md,
        body_html=command.body_html,
    )
    db.add(ann)
    db.flush()
    wanted = tuple(dict.fromkeys(command.department_ids))
    db.add_all(
        AnnouncementDepartment(
            tenant_id=command.tenant_id, announcement_id=ann.id, department_id=one
        )
        for one in wanted
    )
    db.flush()

    if command.cohort_id is not None:
        audience_ids = tuple(
            db.scalars(
                select(Enrollment.person_id)
                .where(Enrollment.tenant_id == command.tenant_id)
                .where(Enrollment.cohort_id == command.cohort_id)
                .where(Enrollment.status == "active")
                .where(Enrollment.role_in_cohort == "student")
            ).all()
        )
    elif not wanted:
        audience_ids = tuple(
            db.scalars(
                select(Enrollment.person_id)
                .where(Enrollment.tenant_id == command.tenant_id)
                .where(Enrollment.status == "active")
                .distinct()
            ).all()
        )
    else:
        audience_ids = ()
    if wanted:
        theirs = departments.members(db, command.tenant_id, wanted)
        audience_ids = tuple(dict.fromkeys((*audience_ids, *theirs)))
    fact = _fact(ann)
    _unchanged(db, boundary)
    if audience_ids:
        try:
            with db.begin_nested():
                fanout(db, fact, audience_ids)
        except Exception as exc:
            logger.warning("announcement notify fan-out failed: %s", exc)
    _unchanged(db, boundary)

    write_audit_event(
        db,
        tenant_id=command.tenant_id,
        actor_type=audit_context.actor_type,
        actor_id=audit_context.actor_id,
        actor_label=audit_context.actor_label,
        actor_party_id=command.author_person_id,
        source_application=audit_context.source_application,
        action="announcement.created",
        entity_type="announcement",
        entity_id=str(ann.id),
    )
    _unchanged(db, boundary)
    return fact


def seen_by(person_id: UUID) -> ColumnElement[bool]:
    """The posts this person reads: not taken down, and for everybody, for a
    class of theirs or for their department. The one rule of who reads what."""

    def for_departments(*and_so: ColumnElement[bool]) -> ColumnElement[bool]:
        # the column is named: a bare EXISTS reads "*", which no reader can see
        return (
            select(AnnouncementDepartment.announcement_id)
            .where(
                AnnouncementDepartment.tenant_id == Announcement.tenant_id,
                AnnouncementDepartment.announcement_id == Announcement.id,
                *and_so,
            )
            .exists()
        )

    classes = (
        select(Enrollment.cohort_id)
        .where(Enrollment.tenant_id == Announcement.tenant_id)
        .where(Enrollment.person_id == person_id)
        .where(Enrollment.status == "active")
    )
    # everybody: no class and no department named
    shown = [
        Announcement.cohort_id.is_(None) & ~for_departments(),
        Announcement.cohort_id.in_(classes),
    ]
    shown += [
        for_departments(AnnouncementDepartment.department_id.in_(theirs))
        for theirs in departments.theirs(person_id)
    ]
    return and_(Announcement.withdrawn_at.is_(None), or_(*shown))


def for_person(
    db: Session,
    *,
    tenant_id: UUID,
    person_id: UUID,
    limit: int,
) -> tuple[AnnouncementFact, ...]:
    """Those for everybody, for a class of theirs or for their department."""
    return tuple(
        _fact(ann)
        for ann in db.scalars(
            for_company(
                select(Announcement)
                .where(Announcement.tenant_id == tenant_id)
                .where(seen_by(person_id))
                .order_by(Announcement.created_at.desc(), Announcement.id.desc())
                .limit(limit),
                db,
                tenant_id,
            )
        )
    )


def list_for_tenant(
    db: Session,
    *,
    tenant_id: UUID,
    limit: int,
) -> tuple[AnnouncementFact, ...]:
    return tuple(
        _fact(ann)
        for ann in db.scalars(
            select(Announcement)
            .where(Announcement.tenant_id == tenant_id)
            .where(Announcement.withdrawn_at.is_(None))
            .order_by(Announcement.created_at.desc())
            .limit(limit)
        ).all()
    )


def add_department(
    db: Session,
    *,
    tenant_id: UUID,
    announcement_id: UUID,
    department_id: UUID,
    fanout: AnnouncementFanout,
) -> None:
    """One more department, and its people are told. A post that went to
    everybody is not narrowed afterwards."""
    ann = db.scalars(
        select(Announcement)
        .where(Announcement.tenant_id == tenant_id)
        .where(Announcement.id == announcement_id)
        .with_for_update()
    ).first()
    if ann is None or ann.withdrawn_at is not None:
        raise ConflictError("This announcement was taken down.", code="blocked")
    named = set(
        db.scalars(
            select(AnnouncementDepartment.department_id).where(
                AnnouncementDepartment.tenant_id == tenant_id,
                AnnouncementDepartment.announcement_id == ann.id,
            )
        )
    )
    if ann.cohort_id is None and not named:
        raise ConflictError("It went to everybody already.", code="blocked")
    if department_id in named:
        raise ConflictError("It is for that department already.", code="blocked")
    db.add(
        AnnouncementDepartment(
            tenant_id=tenant_id,
            announcement_id=ann.id,
            department_id=department_id,
        )
    )
    db.flush()
    theirs = departments.members(db, tenant_id, (department_id,))
    if theirs:
        fanout(db, _fact(ann), theirs)


def delete(db: Session, command: DeleteAnnouncementCommand) -> None:
    """Withdraw it: nobody is shown it any more, and what was said stays."""
    boundary = _transaction(db)
    ann = db.scalars(
        select(Announcement)
        .where(Announcement.tenant_id == command.tenant_id)
        .where(Announcement.id == command.announcement_id)
        .where(Announcement.withdrawn_at.is_(None))
    ).first()
    if ann is not None:
        ann.withdrawn_at = datetime.now(UTC)
        db.flush()
    _unchanged(db, boundary)


__all__ = [
    "add_department",
    "create",
    "delete",
    "for_person",
    "list_for_tenant",
    "seen_by",
]
