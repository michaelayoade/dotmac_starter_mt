"""Completion recomputation serialized on its source aggregate row.

Since lr_0012 the SQL capability ``mod_learning.recompute_completion_v1``
is the sole recompute (and auto-issue) writer; this module delegates to
it and rebuilds the detached result. The lock helpers below remain for
callers that serialize on the aggregate row themselves.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import Select, select, text
from sqlalchemy.orm import Session

from . import events
from .attendance_models import AttendanceCompletion
from .models import Certificate, Course, CourseCompletion
from .progress_contracts import (
    CertificateFact,
    CertificateIssue,
    CompletionCommand,
    CompletionFact,
    CompletionResult,
)
from .skill_points import keepers


def _locked_query(
    *, tenant_id: UUID, person_id: UUID, course_id: UUID
) -> Select[tuple[CourseCompletion]]:
    return (
        select(CourseCompletion)
        .where(
            CourseCompletion.tenant_id == tenant_id,
            CourseCompletion.person_id == person_id,
            CourseCompletion.course_id == course_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def lock_existing_completion(
    db: Session, *, tenant_id: UUID, person_id: UUID, course_id: UUID
) -> CourseCompletion | None:
    return db.scalars(
        _locked_query(tenant_id=tenant_id, person_id=person_id, course_id=course_id)
    ).first()


_RECOMPUTE_CALL = text(
    "SELECT completion_id, first_completion, certificate_id, "
    "certificate_created, cert_event_status, cert_event_id "
    "FROM mod_learning.recompute_completion_v1("
    "CAST(:tenant_id AS pg_catalog.uuid), CAST(:person_id AS pg_catalog.uuid), "
    "CAST(:course_id AS pg_catalog.uuid), "
    "CAST(:now AS pg_catalog.timestamptz))"
)


def _expire_touched(db: Session, payload: CompletionCommand) -> None:
    """Expire identity-map rows the SQL writer may have changed."""
    for obj in list(db.identity_map.values()):
        if (
            isinstance(obj, CourseCompletion | Certificate)
            and obj.tenant_id == payload.tenant_id
            and obj.person_id == payload.person_id
            and obj.course_id == payload.course_id
        ):
            db.expire(obj)


def _give_back(db: Session, payload: CompletionCommand) -> None:
    """Completed again, by any road: a certificate that taking attendance back
    ended gets its own end day again. An end a person set since stays."""
    for held in db.scalars(
        select(AttendanceCompletion).where(
            AttendanceCompletion.tenant_id == payload.tenant_id,
            AttendanceCompletion.person_id == payload.person_id,
            AttendanceCompletion.course_id == payload.course_id,
            AttendanceCompletion.ended_at.is_not(None),
        )
    ).all():
        certificate = db.scalar(
            select(Certificate).where(
                Certificate.tenant_id == payload.tenant_id,
                Certificate.person_id == payload.person_id,
                Certificate.course_id == payload.course_id,
            )
        )
        if certificate is not None and certificate.expires_at == held.ended_at:
            certificate.expires_at = held.end_before
        held.ended_at = held.end_before = None
    db.flush()


def _offer_skill(db: Session, payload: CompletionCommand, rec: Any) -> None:
    found = keepers()
    if not found:
        return
    course = db.scalar(
        select(Course).where(
            Course.tenant_id == payload.tenant_id, Course.id == payload.course_id
        )
    )
    if course is None or course.skill_id is None:
        return
    for keeper in found:
        keeper.earned(
            db,
            payload.tenant_id,
            payload.person_id,
            course.skill_id,
            rec.id,
            course.title,
            company_day(db, payload.tenant_id, rec.completed_at),
        )


def recompute_completion(db: Session, payload: CompletionCommand) -> CompletionResult:
    """Flush required progress/certificate writes in the supplied transaction.

    Delegates to the lr_0012 SQL capability, the sole recompute writer
    (flush first, then targeted expire, as in the lab delegation). The
    caller's role needs EXECUTE on both lr_0012 capabilities, which
    product composition grants; Learning grants them to nobody.
    Course policy columns are read inside the capability (RD-2): the
    command shape is unchanged, and a missing Course row keeps the
    historical rules (fraction 1.0, auto-issue on).

    Supported concurrency uses READ COMMITTED, as in the source service.
    A lock wait does not refresh a preexisting REPEATABLE READ snapshot.
    """
    if not db.in_transaction():
        raise ValueError("completion requires a caller transaction")
    db.flush()
    row = (
        db.execute(
            _RECOMPUTE_CALL,
            {
                "tenant_id": payload.tenant_id,
                "person_id": payload.person_id,
                "course_id": payload.course_id,
                "now": payload.now,
            },
        )
        .mappings()
        .one()
    )
    _expire_touched(db, payload)
    rec = db.get(CourseCompletion, row["completion_id"])
    if rec is None:
        raise RuntimeError("completion row is unavailable after delegation")
    if rec.status == "completed":
        _give_back(db, payload)
        _offer_skill(db, payload, rec)
    certificate = None
    if row["certificate_id"] is not None:
        cert = db.get(Certificate, row["certificate_id"])
        if cert is None:
            raise RuntimeError("certificate row is unavailable after delegation")
        created = bool(row["certificate_created"])
        certificate = CertificateIssue(
            certificate=CertificateFact(
                id=cert.id,
                tenant_id=cert.tenant_id,
                person_id=cert.person_id,
                course_id=cert.course_id,
                serial=cert.serial,
                issued_at=cert.issued_at,
                created_at=cert.created_at,
                updated_at=cert.updated_at,
                expires_at=cert.expires_at,
            ),
            created=created,
            event=(
                events.emission_for(db, row["cert_event_status"], row["cert_event_id"])
                if created
                else None
            ),
        )
    return CompletionResult(
        completion=CompletionFact(
            id=rec.id,
            tenant_id=rec.tenant_id,
            person_id=rec.person_id,
            course_id=rec.course_id,
            status=rec.status,
            pct=rec.pct,
            completed_at=rec.completed_at,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        ),
        first_completion=bool(row["first_completion"]),
        certificate=certificate,
    )


def get_completion(
    db: Session, *, tenant_id: UUID, person_id: UUID, course_id: UUID
) -> CompletionFact | None:
    """Read the stored aggregate without locking, recomputing or issuing.

    This is not a visibility or certificate-eligibility decision. The supplied
    Session retains its normal query/autoflush behavior and caller ownership.
    """
    row = db.scalars(
        select(CourseCompletion).where(
            CourseCompletion.tenant_id == tenant_id,
            CourseCompletion.person_id == person_id,
            CourseCompletion.course_id == course_id,
        )
    ).first()
    if row is None:
        return None
    return CompletionFact(
        id=row.id,
        tenant_id=row.tenant_id,
        person_id=row.person_id,
        course_id=row.course_id,
        status=row.status,
        pct=row.pct,
        completed_at=row.completed_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )
