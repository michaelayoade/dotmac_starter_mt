"""Who came to a class session."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base as KernelBase
from dotmac_kernel.models import Party, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from .delivery_models import ClassSession
from .models import SCHEMA, Course
from .participation_models import Cohort


class SessionAttendance(KernelBase, TimestampMixin):
    __tablename__ = "session_attendance"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "session_id", "person_id", name="uq_session_attendance_person"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            [ClassSession.__table__.c.tenant_id, ClassSession.__table__.c.id],
            ondelete="CASCADE",
            name="fk_session_attendance_session",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="CASCADE",
            name="fk_session_attendance_person",
        ),
        Index("ix_session_attendance_person_id", "person_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    person_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    came: Mapped[bool] = mapped_column(Boolean, nullable=False)


# The class session's page lists who came.
table_words.say(
    SessionAttendance,
    read=("learning.session.read",),
    written_by=(
        "dotmac_learning.records:_mark_one",
        "dotmac_learning.records:_everyone_came",
    ),
    sees=table_words.STAFF,
)


class AttendanceCompletion(KernelBase, TimestampMixin):
    """A person's word that attendance at a class completes its course."""

    __tablename__ = "attendance_completions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "cohort_id",
            "course_id",
            "person_id",
            name="uq_attendance_completions_once",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "cohort_id"],
            [Cohort.__table__.c.tenant_id, Cohort.__table__.c.id],
            ondelete="CASCADE",
            name="fk_attendance_completions_cohort",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "course_id"],
            [Course.__table__.c.tenant_id, Course.__table__.c.id],
            ondelete="CASCADE",
            name="fk_attendance_completions_course",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="CASCADE",
            name="fk_attendance_completions_person",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    cohort_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    course_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    person_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    confirmed_by: Mapped[UUID] = reference(
        "Confirmed by", why="who gave their word, kept as history"
    )
    #: The first time; what was earned before it did not come from it.
    confirmed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    taken_back_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The end day set on the certificate by taking back, and the one it had.
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    end_before: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


table_words.say(
    AttendanceCompletion,
    written_by=(
        "dotmac_learning.attendance_completion:confirm",
        "dotmac_learning.attendance_completion:take_back",
        "dotmac_learning.attendance_completion:_take_back_one",
    ),
    shown=False,
)


ATTENDANCE_TABLES = (
    SessionAttendance.__tablename__,
    AttendanceCompletion.__tablename__,
)

__all__ = ["ATTENDANCE_TABLES", "AttendanceCompletion", "SessionAttendance"]


# what a merge and a retiring do with each column that may name a person
says(AttendanceCompletion.person_id, ignored("their learning as it happened"))
says(SessionAttendance.person_id, ignored("their learning as it happened"))
