"""Attendance that a person has confirmed completes the course its class counts
towards; taking the attendance back takes back what came only from it.

Completion and certificate are written by their own writers: this keeps the
confirmation and asks for the recompute."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_learning.attendance_models import AttendanceCompletion, SessionAttendance
from dotmac_learning.completion import recompute_completion
from dotmac_learning.delivery_models import ClassSession
from dotmac_learning.models import Certificate, CourseCompletion
from dotmac_learning.progress_contracts import CompletionCommand
from dotmac_learning.skill_points import keepers


def came_to(db: Session, tenant_id: UUID, cohort_id: UUID, person: UUID) -> bool:
    """Whether any session of the class has them marked as there."""
    return (
        db.scalar(
            select(SessionAttendance.id)
            .join(
                ClassSession,
                (ClassSession.tenant_id == SessionAttendance.tenant_id)
                & (ClassSession.id == SessionAttendance.session_id),
            )
            .where(
                SessionAttendance.tenant_id == tenant_id,
                SessionAttendance.person_id == person,
                SessionAttendance.came.is_(True),
                ClassSession.cohort_id == cohort_id,
            )
            .limit(1)
        )
        is not None
    )


def _held(
    db: Session, tenant_id: UUID, cohort_id: UUID, person: UUID, course_id: UUID
) -> AttendanceCompletion | None:
    return db.scalar(
        select(AttendanceCompletion).where(
            AttendanceCompletion.tenant_id == tenant_id,
            AttendanceCompletion.cohort_id == cohort_id,
            AttendanceCompletion.course_id == course_id,
            AttendanceCompletion.person_id == person,
        )
    )


def confirm(
    db: Session,
    *,
    tenant_id: UUID,
    cohort_id: UUID,
    course_id: UUID,
    person: UUID,
    by: UUID,
    now: datetime,
) -> bool:
    """False: it stands confirmed already. The caller has seen they came."""
    held = _held(db, tenant_id, cohort_id, person, course_id)
    if held is not None and held.taken_back_at is None:
        return False
    if held is None:
        db.add(
            AttendanceCompletion(
                tenant_id=tenant_id,
                cohort_id=cohort_id,
                course_id=course_id,
                person_id=person,
                confirmed_by=by,
                confirmed_at=now,
            )
        )
    else:
        held.taken_back_at, held.confirmed_by = None, by
    db.flush()
    recompute_completion(
        db,
        CompletionCommand(
            tenant_id=tenant_id, person_id=person, course_id=course_id, now=now
        ),
    )
    return True


def take_back(
    db: Session, *, tenant_id: UUID, cohort_id: UUID, person: UUID, now: datetime
) -> None:
    """Once no session has them as there, the confirmation no longer counts.
    Only what came from it goes: a certificate or completion no older than it,
    which nothing else stands behind. A certificate's validity is ended, never
    the certificate."""
    standing = db.scalars(
        select(AttendanceCompletion).where(
            AttendanceCompletion.tenant_id == tenant_id,
            AttendanceCompletion.cohort_id == cohort_id,
            AttendanceCompletion.person_id == person,
            AttendanceCompletion.taken_back_at.is_(None),
        )
    ).all()
    if not standing or came_to(db, tenant_id, cohort_id, person):
        return
    for held in standing:
        _take_back_one(db, held, now)


def _take_back_one(db: Session, held: AttendanceCompletion, now: datetime) -> None:
    mine = (held.tenant_id, held.person_id, held.course_id)
    before = db.scalar(
        select(CourseCompletion).where(
            CourseCompletion.tenant_id == mine[0],
            CourseCompletion.person_id == mine[1],
            CourseCompletion.course_id == mine[2],
        )
    )
    since = before.completed_at if before is not None else None
    held.taken_back_at = now
    db.flush()
    found = recompute_completion(
        db,
        CompletionCommand(
            tenant_id=mine[0], person_id=mine[1], course_id=mine[2], now=now
        ),
    )
    if found.completion.status == "completed":
        return
    if since is not None and since >= held.confirmed_at:
        for keeper in keepers():
            keeper.withdrawn(db, held.tenant_id, found.completion.id)
    certificate = db.scalar(
        select(Certificate).where(
            Certificate.tenant_id == mine[0],
            Certificate.person_id == mine[1],
            Certificate.course_id == mine[2],
            Certificate.issued_at >= held.confirmed_at,
        )
    )
    if certificate is not None and (
        certificate.expires_at is None or certificate.expires_at > now
    ):
        held.end_before, held.ended_at = certificate.expires_at, now
        certificate.expires_at = now
        db.flush()


__all__ = ["came_to", "confirm", "take_back"]
