"""Staff, contracts, leave and attendance, each said once.

The people directory's own tables are described where they stand (``existing``);
the rest are records of their own. A decision (leave, a correction, the end of
an employment) is made by the module's own functions, never by a form.
"""

from __future__ import annotations

import importlib
from datetime import date, datetime, time
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    flag,
    helped,
    kept,
    lets_go,
    link,
    moment,
    moved_by_facts,
    none,
    quantity,
    reference,
    restricted,
    running,
    secret,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.doctype import position as position_field
from dotmac_kernel.models import Base, Tenant, TimestampMixin
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.needs import must
from dotmac_kernel.party_held import ignored, moves, says
from dotmac_kernel.person_picture import staff_person
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.suggestions import Suggested
from dotmac_kernel.table_words import say
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_people.contracts import (
    AssignmentType,
    EmployeeStatus,
    Standing,
    VacancyRoutingPolicy,
)
from dotmac_people.models import (
    SCHEMA,
    Department,
    Designation,
    Employee,
    EmploymentType,
    Position,
    PositionAssignment,
    StaffShare,
    WorkMailbox,
    register_tables,
)

_PAGE = Use.LIST | Use.PAGE
_FOUND = _PAGE | Use.SEARCH | Use.FILTER
_PICKED = _PAGE | Use.FILTER
_WRITTEN = Use.CREATE | Use.CHANGE
#: Set when made: a parent that never changes can't close a circle.
_ONCE = _PAGE | Use.CREATE


def _about_choices(ctx: Any, record_id: UUID) -> Any:
    from dotmac_people import grievance

    return grievance.about_choices(ctx, record_id)


def _send_choices(ctx: Any, record_id: UUID) -> Any:
    from dotmac_people import grievance

    return grievance.send_choices(ctx, record_id)


def _give_choices(ctx: Any, record_id: UUID) -> Any:
    from dotmac_people import grievance

    return grievance.give_choices(ctx, record_id)


class LeaveStatus(StrEnum):
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REFUSED = "refused"
    CANCELLED = "cancelled"


class EncashStatus(StrEnum):
    ASKED = "asked"
    APPROVED = "approved"
    PAID = "paid"
    CANCELLED = "cancelled"
    REFUSED = "refused"


class Cause(StrEnum):
    """Why a leave balance moved."""

    GRANT = "grant"
    BROUGHT = "brought"
    TAKEN = "taken"
    RETURNED = "returned"
    ENDED = "ended"
    PAID = "paid"
    CORRECTION = "correction"


class Attended(StrEnum):
    PRESENT = "present"
    HALF_DAY = "half_day"
    ABSENT = "absent"
    HOLIDAY = "holiday"
    FROM_HOME = "from_home"


class NotedBy(StrEnum):
    SELF = "self"
    HR = "hr"
    CORRECTION = "correction"


class AttendanceAsk(StrEnum):
    """A correction writes days; the other two are only leave to do so."""

    CORRECTION = "correction"
    COME_LATE = "come_late"
    LEAVE_EARLY = "leave_early"


class CorrectionStatus(StrEnum):
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REFUSED = "refused"


class Ending(StrEnum):
    RESIGNED = "resigned"
    TERMINATED = "terminated"
    RETIRED = "retired"


class Giver(StrEnum):
    PERSON = "person"
    COMPANY = "company"


class Withheld(sa.types.TypeDecorator[str]):
    """Words about one person: the history says that they changed, never what."""

    impl = sa.String(400)
    cache_ok = True
    audit_private = True


class Point(sa.types.TypeDecorator[Decimal]):
    """Part of a position: the history never holds it."""

    impl = sa.Numeric(9, 6)
    cache_ok = True
    audit_private = True


def _rights(code: str) -> dict[str, str]:
    return {"read": f"people.{code}.read", "change": f"people.{code}.change"}


def _plain(code: str, name: str, **more: Any) -> Any:
    return declare_kind(
        code,
        name,
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        **more,
    )


class LeaveType(Record):
    __tablename__ = "leave_types"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_leave_types_code"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "leave_type",
        "Kind of leave",
        **_rights("leave_type"),
        ends="active",
    )

    code: Mapped[str] = text("Code", 40, uses=_FOUND | Use.CREATE)
    name: Mapped[str] = text("Name", 160, uses=_FOUND | _WRITTEN)
    days_a_year: Mapped[int | None] = whole(
        "Days a year", minimum=0, uses=_PAGE | _WRITTEN
    )
    unpaid: Mapped[bool] = flag("Unpaid", False, uses=_PICKED | _WRITTEN)
    counts_holidays: Mapped[bool] = flag(
        "Counts holidays", False, uses=_PAGE | _WRITTEN
    )
    not_in_probation: Mapped[bool] = flag(
        "Not during probation", False, uses=_PAGE | _WRITTEN
    )
    paid_on_leaving: Mapped[bool] = flag(
        "Paid when someone leaves", False, uses=_PAGE | _WRITTEN
    )
    paid_while_employed: Mapped[bool] = flag(
        "May be paid while employed", False, uses=_PAGE | _WRITTEN
    )
    active: Mapped[bool] = flag("Active", True, uses=_PICKED | _WRITTEN)


class EmploymentContract(Record):
    __tablename__ = "employment_contracts"
    __table_args__ = (
        sa.CheckConstraint(
            "ends_on IS NULL OR ends_on >= starts_on", name="ck_contracts_dates"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "employment_contract",
        "Contract",
        title="reference",
        files=True,
        **_rights("contract"),
        ends=kept("An agreed contract of employment."),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    reference: Mapped[str] = text("Reference", 80, uses=_FOUND | _WRITTEN)
    starts_on: Mapped[date] = day("Starts", uses=_PICKED | _WRITTEN)
    ends_on: Mapped[date | None] = day("Ends", uses=_PICKED | _WRITTEN)
    notice_days: Mapped[int | None] = whole(
        "Notice days", minimum=0, uses=_PAGE | _WRITTEN
    )


class EmployeePrivate(Record):
    """What is private about somebody at work. Its rights are given to nobody
    until an administrator does."""

    __tablename__ = "employee_private"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "employee_id", name="uq_private_employee"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "employee_private",
        "Private staff details",
        title="nationality",
        unrecorded=("nationality",),
        no_export="Private",
        no_import="Private",
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "nationality",
                    "tax_changed",
                    "pension_changed",
                    "identity_changed",
                    "housing_changed",
                ),
                changes=("nationality",),
                secrets=(
                    "tax_secret_sealed",
                    "pension_secret_sealed",
                    "identity_secret_sealed",
                    "housing_secret_sealed",
                ),
                attaches=True,
                does=(
                    "handbook_read",
                    "description_read",
                    "add_details",
                    "dates_quiet",
                    "dates_heard",
                ),
                named="My details",
            ),
        ),
        **_rights("private"),
        ends=kept("Part of the employment record."),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    nationality: Mapped[str | None] = text("Nationality", 2, uses=_PAGE | _WRITTEN)
    tax_secret_sealed: Mapped[Any] = secret(
        "Tax number", changed="tax_changed", show="people.private.show"
    )
    tax_changed: Mapped[datetime | None] = moment("Tax number changed", uses=Use.PAGE)
    pension_secret_sealed: Mapped[Any] = secret(
        "Pension number", changed="pension_changed", show="people.private.show"
    )
    pension_changed: Mapped[datetime | None] = moment(
        "Pension number changed", uses=Use.PAGE
    )
    identity_secret_sealed: Mapped[Any] = secret(
        "Identity number", changed="identity_changed", show="people.private.show"
    )
    identity_changed: Mapped[datetime | None] = moment(
        "Identity number changed", uses=Use.PAGE
    )
    medical_secret_sealed: Mapped[Any] = secret(
        "Medical notes", changed="medical_changed", show="people.medical.show"
    )
    medical_changed: Mapped[datetime | None] = moment(
        "Medical notes changed", uses=Use.PAGE
    )
    housing_secret_sealed: Mapped[Any] = secret(
        "Housing fund number", changed="housing_changed", show="people.private.show"
    )
    housing_changed: Mapped[datetime | None] = moment(
        "Housing fund number changed", uses=Use.PAGE
    )


class Grade(Record):
    __tablename__ = "grades"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_grades_code"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "grade",
        "Grade",
        **_rights("grade"),
        ends="active",
    )

    code: Mapped[str] = text("Code", 20, uses=_FOUND | Use.CREATE)
    name: Mapped[str] = text("Name", 100, uses=_FOUND | _WRITTEN)
    rank: Mapped[int | None] = whole("Order", uses=_PAGE | _WRITTEN)
    description: Mapped[str | None] = text("Description", uses=Use.PAGE | _WRITTEN)
    active: Mapped[bool] = flag("Active", True, uses=_PICKED | _WRITTEN)


class Dependant(Record):
    """A dependant or somebody to call. Private: its own rights."""

    __tablename__ = "dependants"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _plain(
        "dependant",
        "Dependant or emergency contact",
        title="name",
        unrecorded=("name", "relation", "phone", "born_on", "emergency_contact"),
        no_export="Private",
        no_import="Private",
        must=(must("phone", when=(("emergency_contact", "is", True),)),),
        **_rights("dependant"),
        ends="ended_on",
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    name: Mapped[str] = text("Name", 160, uses=_PAGE | _WRITTEN)
    relation: Mapped[str] = text("Relation", 60, uses=_PAGE | _WRITTEN)
    phone: Mapped[str | None] = text("Phone", 40, uses=Use.PAGE | _WRITTEN)
    born_on: Mapped[date | None] = day("Born", uses=Use.PAGE | _WRITTEN)
    emergency_contact: Mapped[bool] = flag(
        "Call in an emergency", False, uses=_PAGE | _WRITTEN
    )
    ended_on: Mapped[date | None] = day("Ended", uses=_PAGE)


class LeavingNotice(Record):
    """Notice that somebody leaves: given by whom, when, and their last day. It
    stands until it is taken back or the employment is ended on it."""

    __tablename__ = "leaving_notices"
    __table_args__ = (
        sa.CheckConstraint("last_day >= given_on", name="ck_leaving_notices_dates"),
        sa.Index(
            "uq_leaving_notices_standing",
            "tenant_id",
            "employee_id",
            unique=True,
            postgresql_where=sa.text("withdrawn_on IS NULL AND taken_on IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "leaving_notice",
        "Leaving notice",
        title="given_on",
        # their own only: given and read, never changed or taken back
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=("given_on", "last_day", "why_shorter", "withdrawn_on"),
                creates=("last_day", "why_shorter"),
                named="My notice",
            ),
        ),
        no_import="Given by a command",
        **_rights("leaving_notice"),
        ends="withdrawn_on",
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    given_by: Mapped[str] = choice("Given by", Giver, uses=_PICKED)
    how: Mapped[str] = choice("Kind of leaving", Ending, uses=_PICKED)
    given_on: Mapped[date] = day("Given on", uses=_PICKED)
    last_day: Mapped[date] = day("Last day", uses=_PICKED)
    why_shorter: Mapped[str | None] = text(
        "Why shorter than the notice", 400, uses=Use.PAGE
    )
    withdrawn_on: Mapped[date | None] = day("Taken back on", uses=_PAGE)
    taken_on: Mapped[date | None] = day("Ended on it", uses=_PAGE)


class Suspension(Record):
    """Somebody stood down for a time, with or without pay."""

    __tablename__ = "suspensions"
    __table_args__ = (
        sa.CheckConstraint(
            "until_day IS NULL OR until_day >= from_day", name="ck_suspensions_dates"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "suspension",
        "Suspension",
        title="from_day",
        unrecorded=("explanation", "lifted_reason"),
        no_export="Private",
        no_import="Private",
        **_rights("suspension"),
        ends=kept("Part of the employment record."),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    from_day: Mapped[date] = day("From", uses=_PICKED | _WRITTEN)
    #: Empty: until lifted.
    until_day: Mapped[date | None] = day("Until", uses=_PAGE | _WRITTEN)
    with_pay: Mapped[bool] = flag("With pay", True, uses=_PICKED | _WRITTEN)
    explanation: Mapped[str] = text("Why", 400, uses=Use.PAGE | _WRITTEN)
    #: Lifting keeps the suspension: when it was lifted, why and by whom.
    lifted_on: Mapped[date | None] = day("Lifted", uses=_PAGE)
    lifted_reason: Mapped[str | None] = text("Why lifted", 400, uses=Use.PAGE)
    lifted_by: Mapped[UUID | None] = mapped_column()
    #: Lifted before its first day: kept, and holds for no day.
    never_held: Mapped[bool] = mapped_column(default=False, server_default=sa.false())
    #: The kernel's hold on their access for these days.
    hold_id: Mapped[UUID | None] = mapped_column()


class Qualification(Record):
    __tablename__ = "qualifications"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _plain(
        "qualification",
        "Qualification",
        title="subject",
        # the paper itself: a licence, a permit, a certificate
        files=True,
        **_rights("qualification"),
        ends=kept("What a person has shown they hold."),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    kind_of: Mapped[str] = text("Kind", 80, uses=_FOUND | _WRITTEN)
    subject: Mapped[str] = text("Subject", 160, uses=_FOUND | _WRITTEN)
    school: Mapped[str | None] = text("School or issuer", 160, uses=_PAGE | _WRITTEN)
    ends_on: Mapped[date | None] = day("Valid until", uses=_PAGE | _WRITTEN)
    finished_year: Mapped[int | None] = whole("Year", uses=_PAGE | _WRITTEN)


class RequiredCourse(Record):
    """A course everybody with a job title must have finished by a date."""

    __tablename__ = "required_courses"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "designation_id",
            "course_code",
            name="uq_required_courses_title_course",
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "required_course",
        "Required course",
        title="course_code",
        **_rights("required_course"),
        ends="ended_on",
    )

    designation_id: Mapped[UUID] = link("job_title", "Job title", uses=_ONCE)
    course_code: Mapped[str] = text("Course code", 120, uses=_FOUND | _WRITTEN)
    required_by: Mapped[date] = day("Done by", uses=_PAGE | _WRITTEN)
    ended_on: Mapped[date | None] = day("Ended", uses=_PAGE)


class _Row(Base, TimestampMixin):
    """A table written by the module's own functions only."""

    __abstract__ = True

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )


def _of(table: str, *columns: sa.schema.SchemaItem, employee: bool = True) -> Any:
    links: tuple[sa.schema.SchemaItem, ...] = (
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
    )
    if employee:
        links += (
            sa.ForeignKeyConstraint(
                ["tenant_id", "employee_id"],
                [f"{SCHEMA}.employees.tenant_id", f"{SCHEMA}.employees.id"],
                ondelete="RESTRICT",
                name=f"fk_{table}_employee",
            ),
            sa.Index(f"ix_{table}_employee", "tenant_id", "employee_id"),
        )
    return (*links, *columns, schema_table_args(SCHEMA))


def _leave_type(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "leave_type_id"],
        [f"{SCHEMA}.leave_types.tenant_id", f"{SCHEMA}.leave_types.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_leave_type",
    )


def _one_of(values: type[StrEnum]) -> sa.Enum:
    return sa.Enum(
        values,
        native_enum=False,
        values_callable=lambda cls: [item.value for item in cls],
        length=max(len(item.value) for item in values),
    )


_MOMENT = sa.DateTime(timezone=True)


class EmploymentPeriod(_Row):
    """One ended employment, kept when somebody is taken on again."""

    __tablename__ = "employment_periods"
    __table_args__ = _of("employment_periods")

    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    started_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    ended_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    how: Mapped[Ending] = mapped_column(_one_of(Ending), nullable=False)
    #: Why, and who ordered it: not on any list.
    reason: Mapped[str] = mapped_column(Withheld(), nullable=False)
    ordered_by: Mapped[UUID] = reference(
        "Ordered by", why="who did it, kept as history"
    )
    #: When the sign-in was closed; empty until the last day is reached.
    closed_at: Mapped[datetime | None] = mapped_column(_MOMENT)
    #: What taking the ending back returns: the status, and the notice it took.
    status_before: Mapped[str | None] = mapped_column(sa.String(20))
    notice_id: Mapped[UUID | None] = reference(
        "Notice", why="the notice this ending took, kept as history"
    )
    #: An ending taken back stays here, marked; nothing else counts it.
    taken_back_at: Mapped[datetime | None] = mapped_column(_MOMENT)
    changed_by_id: Mapped[UUID | None] = reference(
        "Changed by", why="who moved or took it back, kept as history"
    )
    changed_why: Mapped[str | None] = mapped_column(Withheld())


class LeaveRequest(_Row):
    __tablename__ = "leave_requests"
    __table_args__ = _of(
        "leave_requests",
        _leave_type("leave_requests"),
        sa.CheckConstraint("until_day >= from_day", name="ck_leave_requests_dates"),
        sa.Index("ix_leave_requests_asked", "tenant_id", "asked_party_id", "status"),
    )

    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    leave_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    from_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    until_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    days: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    status: Mapped[LeaveStatus] = mapped_column(_one_of(LeaveStatus), nullable=False)
    half_day: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False)
    #: Private: the person's own page only.
    reason: Mapped[str | None] = mapped_column(Withheld())
    asked_party_id: Mapped[UUID | None] = reference(
        "Asked of", why="a person in Party, kept as history"
    )
    decided_by: Mapped[UUID | None] = reference(
        "Decided by", why="who did it, kept as history"
    )
    decided_at: Mapped[datetime | None] = mapped_column(_MOMENT)
    refusal: Mapped[str | None] = mapped_column(Withheld())


class LeaveMovement(_Row):
    """One step of a balance. Rows are added, never changed."""

    __tablename__ = "leave_movements"
    __table_args__ = _of(
        "leave_movements",
        _leave_type("leave_movements"),
        sa.UniqueConstraint(
            "tenant_id", "request_id", "cause", name="uq_leave_movements_once"
        ),
    )

    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    leave_type_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    year: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    days: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    cause: Mapped[Cause] = mapped_column(_one_of(Cause), nullable=False)
    request_id: Mapped[UUID | None] = reference(
        "Request", why="what moved the balance, kept as history"
    )
    note: Mapped[str | None] = mapped_column(Withheld())
    made_by: Mapped[UUID] = reference("Made by", why="who did it, kept as history")


class AttendanceDay(_Row):
    __tablename__ = "attendance_days"
    __table_args__ = _of(
        "attendance_days",
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "on_day", name="uq_attendance_day"
        ),
    )

    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    on_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    came_at: Mapped[datetime | None] = mapped_column(_MOMENT)
    left_at: Mapped[datetime | None] = mapped_column(_MOMENT)
    status: Mapped[Attended] = mapped_column(_one_of(Attended), nullable=False)
    noted: Mapped[NotedBy] = mapped_column(_one_of(NotedBy), nullable=False)
    remark: Mapped[str | None] = mapped_column(Withheld())
    #: How far outside their work place's distance they were, in metres.
    came_away_metres: Mapped[int | None] = mapped_column(sa.Integer())
    left_away_metres: Mapped[int | None] = mapped_column(sa.Integer())
    #: Where the person was when they checked in or out, kept only when the
    #: company asks it. On no list: the person and who approves see it.
    came_latitude: Mapped[Decimal | None] = mapped_column(Point())
    came_longitude: Mapped[Decimal | None] = mapped_column(Point())
    left_latitude: Mapped[Decimal | None] = mapped_column(Point())
    left_longitude: Mapped[Decimal | None] = mapped_column(Point())


class AttendanceCorrection(_Row):
    __tablename__ = "attendance_corrections"
    __table_args__ = _of(
        "attendance_corrections",
        sa.CheckConstraint("until_day >= from_day", name="ck_corrections_dates"),
    )

    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    from_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    until_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    status: Mapped[CorrectionStatus] = mapped_column(
        _one_of(CorrectionStatus), nullable=False
    )
    explanation: Mapped[str] = mapped_column(Withheld(), nullable=False)
    #: A check-in or check-out that was forgotten, on the company's clock.
    came_time: Mapped[time | None] = mapped_column(sa.Time())
    left_time: Mapped[time | None] = mapped_column(sa.Time())
    ask: Mapped[AttendanceAsk] = mapped_column(
        _one_of(AttendanceAsk),
        nullable=False,
        default=AttendanceAsk.CORRECTION,
        server_default=AttendanceAsk.CORRECTION.value,
    )
    asked_party_id: Mapped[UUID | None] = reference(
        "Asked of", why="a person in Party, kept as history"
    )
    decided_by: Mapped[UUID | None] = reference(
        "Decided by", why="who did it, kept as history"
    )
    decided_at: Mapped[datetime | None] = mapped_column(_MOMENT)


for _model in (
    EmploymentPeriod,
    LeaveRequest,
    LeaveMovement,
    AttendanceDay,
    AttendanceCorrection,
):
    audited()(_model)

# ── The directory's own tables, described where they stand ──────────────────

for _model, _code, _name in (
    (Department, "staff_department", "Department"),
    (Designation, "job_title", "Job title"),
    (EmploymentType, "employment_type", "Employment type"),
):
    _fields: dict[str, Any] = {
        "code": text("Code", 20, uses=_FOUND | Use.CREATE),
        "name": text("Name", 100, uses=_FOUND | _WRITTEN),
        "description": text("Description", uses=Use.PAGE | _WRITTEN),
        "is_active": flag("Active", True, uses=_PICKED | _WRITTEN),
    }
    if _model is Designation:
        _fields["return_group"] = helped(
            text("Return group", 40, uses=_PAGE | _WRITTEN),
            "One of the return groups in the staff settings. A regulator's "
            "return counts staff by it.",
        )
    if _model is Department:
        _fields["parent_id"] = link("staff_department", "Part of", uses=_ONCE)
    existing(
        _model,
        _plain(_code, _name, ends="is_active", **_rights(_code)),
        forms=True,
        **_fields,
    )

existing(
    Employee,
    forms=True,
    declared=declare_kind(
        "employee",
        "Staff member",
        lifecycle=moved_by_facts(
            "status",
            "follows hiring, leave, suspension and the end of the employment",
            start="ACTIVE",
            running=("ACTIVE", "ON_LEAVE", "SUSPENDED"),
            moves={
                "ACTIVE": (
                    "ON_LEAVE",
                    "SUSPENDED",
                    "RESIGNED",
                    "TERMINATED",
                    "RETIRED",
                ),
                "ON_LEAVE": (
                    "ACTIVE",
                    "SUSPENDED",
                    "RESIGNED",
                    "TERMINATED",
                    "RETIRED",
                ),
                "SUSPENDED": ("ACTIVE", "RESIGNED", "TERMINATED", "RETIRED"),
                "RESIGNED": ("ACTIVE", "ON_LEAVE", "SUSPENDED"),
                "TERMINATED": ("ACTIVE", "ON_LEAVE", "SUSPENDED"),
                "RETIRED": ("ACTIVE", "ON_LEAVE", "SUSPENDED"),
            },
            movers={
                "ACTIVE": (
                    "dotmac_people.service:take_on",
                    "dotmac_people.work:follow_leave",
                    "dotmac_people.work:follow_suspension",
                    "dotmac_people.work:lift_suspension",
                    "dotmac_people.ending:_as_before",
                ),
                "ON_LEAVE": (
                    "dotmac_people.work:follow_leave",
                    "dotmac_people.ending:_as_before",
                ),
                "SUSPENDED": (
                    "dotmac_people.work:follow_suspension",
                    "dotmac_people.ending:_as_before",
                ),
                "RESIGNED": ("dotmac_people.work:end_employment",),
                "TERMINATED": ("dotmac_people.work:end_employment",),
                "RETIRED": ("dotmac_people.work:end_employment",),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="employee_name",
        plural="Staff",
        # papers HR keeps on the record itself
        files=True,
        **_rights("employee"),
        ends=kept("Part of the employment record."),
        same_record=("staff_number:employee_code",),
        # D-1641: who reads staff reads "Standing", never why somebody is away
        # or how they left; the history says only that the status changed
        unrecorded=("status",),
    ),
    employee_name=text("Name", 200, uses=_FOUND),
    employee_code=text("Number", 30, uses=_FOUND),
    grade_id=link("grade", "Grade", uses=_PICKED),
    work_place_id=link("work_place", "Work place", uses=_PICKED),
    status=choice("Status", EmployeeStatus),
    standing=choice("Standing", Standing, uses=_PICKED | Use.FILE | Use.API),
    department_id=link("staff_department", "Department", uses=_PICKED),
    designation_id=link("job_title", "Job title", uses=_PICKED),
    employment_type_id=link("employment_type", "Employment type", uses=_PICKED),
    date_of_joining=day("Started", uses=_PAGE | Use.FILTER),
    # D-1685: a last day still ahead says who is leaving before they are told
    date_of_leaving=restricted(day("Last day", uses=_PAGE), "people.last_day.read"),
    returns_on=restricted(day("Comes back on", uses=_PAGE), "people.last_day.read"),
    probation_end_date=day("Probation until", uses=Use.PAGE),
    confirmation_date=day("Confirmed on", uses=Use.PAGE),
    dates_quiet=flag(
        "Keeps their dates from colleagues", False, uses=Use.PAGE | Use.FILTER
    ),
)

staff_person(Employee, "party_id")

# The work mailbox asked for one of them. Its state follows the mail server's
# answers; nobody presses it on this record, so no page, list, file or API
# serves it (screen_only): the staff record says where it stands.
existing(
    WorkMailbox,
    declare_kind(
        "work_mailbox",
        "Work mailbox",
        plural="Work mailboxes",
        lifecycle=moved_by_facts(
            "state",
            "moved by what the mail server answers and by their leaving",
            start="asked",
            moves={
                "asked": ("made", "choose", "closing"),
                "choose": ("asked", "closing"),
                "made": ("closing",),
                "closing": ("closed", "not_closed"),
                "closed": ("asked",),
            },
            movers={
                "asked": (
                    "dotmac_people.mailbox:_again",
                    "dotmac_people.mailbox_link:_set",
                ),
                "made": ("dotmac_people.mailbox_link:_set",),
                "choose": ("dotmac_people.mailbox_link:_set",),
                "closing": ("dotmac_people.mailbox_link:_set",),
                "closed": ("dotmac_people.mailbox_link:_set",),
                "not_closed": ("dotmac_people.mailbox_link:_set",),
            },
        ),
        sees=THROUGH_PARENT,
        parent="employee_id",
        title="address",
        screen_only="It is shown on the staff record only.",
        ends=kept("An address once ours stays taken, also after its person left."),
        made_by=("dotmac_people.mailbox_link:_record",),
        **_rights("employee"),
    ),
    private=("private_address",),
    employee_id=link("employee", "Staff member", uses=Use.LIST),
)

existing(
    Position,
    _plain(
        "position",
        "Position",
        must=(must("department_id", when=(("is_department_head", "is", True),)),),
        **_rights("position"),
        ends="is_active",
        same_record=("code",),
    ),
    forms=True,
    code=text("Code", 40, uses=_FOUND | Use.CREATE),
    name=text("Name", 160, uses=_FOUND | _WRITTEN),
    department_id=link("staff_department", "Department", uses=_PICKED | _WRITTEN),
    designation_id=link("job_title", "Job title", uses=_PAGE | _WRITTEN),
    parent_id=link("position", "Reports to", uses=_ONCE),
    is_department_head=flag("Head of the department", False, uses=_PAGE | _WRITTEN),
    vacancy_routing_policy=choice(
        "If nobody holds it (leave still holds)",
        VacancyRoutingPolicy,
        uses=_PAGE | _WRITTEN,
    ),
    is_active=flag("Active", True, uses=_PICKED | _WRITTEN),
)

existing(
    PositionAssignment,
    _plain(
        "position_assignment",
        "Position held",
        title="start_date",
        plural="Positions held",
        **_rights("position_assignment"),
        ends="end_date",
        never_from_file=(
            "It says who holds a position, which can decide who approves: set on the "
            "position's page."
        ),
    ),
    forms=True,
    employee_id=link("employee", "Staff member", uses=_ONCE),
    position_id=link("position", "Position", uses=_ONCE),
    assignment_type=choice("Kind", AssignmentType, uses=_ONCE),
    start_date=day("From", uses=_ONCE),
    end_date=day("Until", uses=_ONCE),
)

existing(
    EmploymentPeriod,
    _plain(
        "employment_period",
        "Ended employment",
        title="ended_on",
        **_rights("employment_period"),
        ends=kept("Part of the employment record."),
    ),
    employee_id=link("employee", "Staff member", uses=_PICKED),
    started_on=day("Started", uses=_PAGE),
    ended_on=day("Last day", uses=_PICKED),
    how=choice("Kind of leaving", Ending, uses=_PICKED),
    closed_at=moment("Access ended", uses=_PAGE),
)

# The list another application reads. A job keeps it; rows are never removed,
# so that the other side is told who has gone. The e-mail is in no page here:
# only a key with its own scope reads it.
existing(
    StaffShare,
    declare_kind(
        "staff_share",
        "Staff told to another application",
        read="people.staff_share.read",
        change="people.staff_share.read",
        lifecycle=none("kept by a job from the staff records"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("The other application is told who has gone."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("people.staff_share",),
    ),
    private=("email",),
    name=text("Name", 200, uses=Use.LIST),
)
existing(
    LeaveRequest,
    declare_kind(
        "leave_request",
        "Leave request",
        read="people.leave.read",
        change="people.leave.change",
        lifecycle=steps(
            "status",
            start="submitted",
            running=("submitted", "approved"),
            actions=(
                action(
                    "approve",
                    "Approve",
                    right="people.leave.approve",
                    from_states=("submitted",),
                    to="approved",
                    decides=True,
                    # ticked rows: each is still decided by its own command
                    bulk=True,
                    undone_by="cancel",
                ),
                lets_go(
                    action(
                        "refuse",
                        "Refuse",
                        right="people.leave.approve",
                        from_states=("submitted",),
                        to="refused",
                        reason=True,
                        decides=True,
                        # one row at a time: each is told its own reason
                        undone_by="can't be undone, because a new leave request is made "
                        "instead",
                    )
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="people.leave.decide",
                        from_states=("submitted", "approved"),
                        to="cancelled",
                        undone_by="can't be undone, because a new leave request is made "
                        "instead",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="from_day",
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "from_day",
                    "until_day",
                    "leave_type_id",
                    "days",
                    "status",
                    "decided_at",
                ),
                actions=("cancel",),
                named="My leave",
            ),
        ),
        ends=kept("A request is refused or cancelled; it stays."),
    ),
    employee_id=link("employee", "Staff member", uses=_PICKED),
    leave_type_id=link("leave_type", "Kind of leave", uses=_PICKED),
    from_day=day("From", uses=_PICKED),
    until_day=day("Until", uses=_PICKED),
    days=quantity("Days", uses=_PAGE),
    status=choice("Status", LeaveStatus, uses=_PICKED),
    decided_at=moment("Decided", uses=_PAGE),
)

existing(
    LeaveMovement,
    _plain(
        "leave_movement",
        "Leave movement",
        title="year",
        **_rights("leave_movement"),
        ends=kept("A step of a leave balance; never changed."),
    ),
    employee_id=link("employee", "Staff member", uses=_PICKED),
    leave_type_id=link("leave_type", "Kind of leave", uses=_PICKED),
    year=whole("Year", uses=_PICKED),
    days=quantity("Days", minimum=None, uses=_PAGE),
    cause=choice("Why", Cause, uses=_PICKED),
)

existing(
    AttendanceDay,
    _plain(
        "attendance_day",
        "Attendance",
        title="on_day",
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "on_day",
                    "came_at",
                    "left_at",
                    "status",
                ),
                named="My attendance",
            ),
        ),
        **_rights("attendance"),
        ends=kept("Attendance is evidence for pay and discipline."),
    ),
    employee_id=link("employee", "Staff member", uses=_PICKED),
    on_day=day("Day", uses=_PICKED),
    came_at=moment("In", uses=_PAGE),
    left_at=moment("Out", uses=_PAGE),
    came_away_metres=whole("In, metres away", uses=Use.PAGE),
    left_away_metres=whole("Out, metres away", uses=Use.PAGE),
    status=choice("Status", Attended, uses=_PICKED),
    noted=choice("Noted by", NotedBy, uses=_PAGE),
)

existing(
    AttendanceCorrection,
    declare_kind(
        "attendance_correction",
        "Attendance correction",
        read="people.attendance_correction.read",
        change="people.attendance_correction.change",
        lifecycle=running("status", "submitted"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="from_day",
        ends=kept("Attendance is evidence for pay and discipline."),
    ),
    employee_id=link("employee", "Staff member", uses=_PICKED),
    from_day=day("From", uses=_PICKED),
    until_day=day("Until", uses=_PAGE),
    status=choice("Status", CorrectionStatus, uses=_PICKED),
    ask=choice("What", AttendanceAsk, uses=_PICKED),
    decided_at=moment("Decided", uses=_PAGE),
)


def _own_right(code: str, name: str, lifecycle: Any, title: str, **more: Any) -> Any:
    return declare_kind(
        code,
        name,
        lifecycle=lifecycle,
        sees=EVERYONE_WITH_THE_RIGHT,
        title=title,
        **_rights(code),
        **more,
    )


def _step(
    code: str,
    label: str,
    kind: str,
    right: str,
    from_states: tuple[str, ...],
    to: str,
    **more: Any,
) -> Any:
    return action(
        code,
        label,
        right=f"people.{kind}.{right}",
        from_states=from_states,
        to=to,
        **more,
    )


class ChangeStatus(StrEnum):
    PLANNED = "planned"
    APPLIED = "applied"
    CANCELLED = "cancelled"


class AbsenceStatus(StrEnum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    DISMISSED = "dismissed"


class ShiftStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


class SwapStatus(StrEnum):
    ASKED = "asked"
    APPROVED = "approved"
    REFUSED = "refused"


class PrivateNumber(StrEnum):
    TAX = "tax"
    PENSION = "pension"
    IDENTITY = "identity"
    HOUSING = "housing"


class NumberChangeStatus(StrEnum):
    ASKED = "asked"
    AGREED = "agreed"
    REFUSED = "refused"


class HandbookStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"


class CaseStatus(StrEnum):
    DRAFT = "draft"
    OPENED = "opened"
    ANSWERED = "answered"
    DECIDED = "decided"
    CLOSED = "closed"
    WITHDRAWN = "withdrawn"


class HourRate(Record):
    """What an hour of work costs, by job title or grade, from a date. It is set
    by hand and read from no salary."""

    __tablename__ = "hour_rates"
    __table_args__ = (
        sa.CheckConstraint(
            "(designation_id IS NULL) <> (grade_id IS NULL)",
            name="ck_hour_rates_one_of",
        ),
        sa.CheckConstraint("rate >= 0", name="ck_hour_rates_rate"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "hour_rate",
        "Hour rate",
        title="from_day",
        # a rate for neither is never used
        must=(must("designation_id", "grade_id"),),
        **_rights("hour_rate"),
        ends=kept("Costs were worked out with it."),
        unrecorded=("rate",),
    )

    designation_id: Mapped[UUID | None] = link(
        "job_title", "Job title", uses=_PICKED | _WRITTEN
    )
    grade_id: Mapped[UUID | None] = link("grade", "Grade", uses=_PICKED | _WRITTEN)
    from_day: Mapped[date] = day("From", uses=_PICKED | _WRITTEN)
    rate: Mapped[Decimal] = amount(
        "An hour", currency="currency_code", uses=_PAGE | _WRITTEN
    )
    currency_code: Mapped[str] = currency("Currency", uses=_PAGE | _WRITTEN)


class StaffChange(Record):
    """A promotion or transfer from a date. Empty fields stay as they are."""

    __tablename__ = "staff_changes"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _own_right(
        "staff_change",
        "Dated change",
        running("status", "planned"),
        "from_day",
        must=(must("department_id", "designation_id", "grade_id"),),
        ends=kept("Part of the employment record."),
        never_from_file="It changes a person's job on its date by itself.",
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    from_day: Mapped[date] = day("From", uses=_PICKED | _WRITTEN)
    department_id: Mapped[UUID | None] = link(
        "staff_department", "Department", uses=_PAGE | _WRITTEN
    )
    designation_id: Mapped[UUID | None] = link(
        "job_title", "Job title", uses=_PAGE | _WRITTEN
    )
    grade_id: Mapped[UUID | None] = link("grade", "Grade", uses=_PAGE | _WRITTEN)
    #: Why a person moves: for who may see staff's private details.
    note: Mapped[str | None] = restricted(
        text("Note", 400, uses=Use.PAGE | _WRITTEN), "people.private.read"
    )
    #: The daily job applies it on its date.
    status: Mapped[str] = choice("Status", ChangeStatus, uses=_PICKED)


class LeaveEncashment(Record):
    """Unused days asked to be paid while the person stays."""

    __tablename__ = "leave_encashments"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _own_right(
        "leave_encashment",
        "Leave payout",
        steps(
            "status",
            start="asked",
            running=("asked", "approved"),
            # payroll writes the payslip that paid it, and takes it off again
            open={"payslip_id": ("*",)},
            actions=(
                _step(
                    "approve",
                    "Approve",
                    "leave_encashment",
                    "approve",
                    ("asked",),
                    "approved",
                    decides=True,
                    undone_by="cancel",
                ),
                _step(
                    "refuse",
                    "Refuse",
                    "leave_encashment",
                    "approve",
                    ("asked",),
                    "refused",
                    decides=True,
                    undone_by="can't be undone, because it is asked again",
                ),
                _step(
                    "cancel",
                    "Cancel",
                    "leave_encashment",
                    "change",
                    ("asked", "approved"),
                    "cancelled",
                    undone_by="can't be undone, because it is asked again",
                ),
                # payroll's own, as it posts or reverses a pay run: nobody presses
                _step(
                    "mark_paid",
                    "Paid on a payslip",
                    "leave_encashment",
                    "approve",
                    ("approved",),
                    "paid",
                    job_only=True,
                    inside=("dotmac_people.payroll_fact_calls:encash_paid",),
                    undone_by="take_back_paid",
                ),
                _step(
                    "take_back_paid",
                    "Payslip reversed",
                    "leave_encashment",
                    "approve",
                    ("paid",),
                    "approved",
                    job_only=True,
                    inside=("dotmac_people.payroll_fact_calls:encash_returned",),
                    undone_by="mark_paid",
                ),
            ),
        ),
        "year",
        ends=kept("Money asked for and paid, with who agreed."),
        never_from_file="It asks for leave to be paid out.",
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    leave_type_id: Mapped[UUID] = link("leave_type", "Kind of leave", uses=_ONCE)
    year: Mapped[int] = whole("Year", minimum=2000, uses=_PICKED | Use.CREATE)
    days: Mapped[Decimal] = quantity("Days", uses=_PAGE | Use.CREATE)
    status: Mapped[str] = choice("Status", EncashStatus, uses=_PICKED)
    decided_by: Mapped[UUID | None] = reference(
        "Decided by", why="who did it, kept as history"
    )
    decided_at: Mapped[datetime | None] = moment("Decided", uses=_PAGE)
    payslip_id: Mapped[UUID | None] = reference(
        "Payslip", why="the payslip that paid it, kept as history"
    )


class AbsenceProposal(Record):
    """A working day with neither attendance nor leave. A person decides."""

    __tablename__ = "absence_proposals"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "on_day", name="uq_absence_proposals_day"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _own_right(
        "absence_proposal",
        "Proposed absence",
        steps(
            "status",
            start="proposed",
            actions=(
                _step(
                    "confirm",
                    "Confirm",
                    "absence_proposal",
                    "decide",
                    ("proposed",),
                    "confirmed",
                    undone_by="take_back",
                ),
                lets_go(
                    _step(
                        "take_back",
                        "Take the confirmation back",
                        "absence_proposal",
                        "decide",
                        ("confirmed",),
                        "proposed",
                        reason=True,
                        undone_by="confirm",
                    )
                ),
                lets_go(
                    _step(
                        "dismiss",
                        "Dismiss",
                        "absence_proposal",
                        "decide",
                        ("proposed",),
                        "dismissed",
                        undone_by="can't be undone, because a dismissed proposal is only a "
                        "proposal",
                    )
                ),
            ),
        ),
        "on_day",
        ends=kept("A proposal is confirmed or dismissed; it stays."),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    on_day: Mapped[date] = day("Day", uses=_PICKED | Use.CREATE)
    status: Mapped[str] = choice("Status", AbsenceStatus, uses=_PICKED)


class RotaPattern(Record):
    """The days and hours that shifts are planned from."""

    __tablename__ = "rota_patterns"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "name", name="uq_rota_patterns_name"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "rota_pattern",
        "Shift pattern",
        **_rights("rota_pattern"),
        ends="is_active",
    )

    name: Mapped[str] = text("Name", 160, uses=_FOUND | _WRITTEN)
    #: "HH:MM", where the organisation is. An end at or before the start is the
    #: next day.
    starts: Mapped[str] = text("Starts at", 5, uses=_PAGE | _WRITTEN)
    ends: Mapped[str] = text("Ends at", 5, uses=_PAGE | _WRITTEN)
    monday: Mapped[bool] = flag("Monday", False, uses=_PAGE | _WRITTEN)
    tuesday: Mapped[bool] = flag("Tuesday", False, uses=_PAGE | _WRITTEN)
    wednesday: Mapped[bool] = flag("Wednesday", False, uses=_PAGE | _WRITTEN)
    thursday: Mapped[bool] = flag("Thursday", False, uses=_PAGE | _WRITTEN)
    friday: Mapped[bool] = flag("Friday", False, uses=_PAGE | _WRITTEN)
    saturday: Mapped[bool] = flag("Saturday", False, uses=_PAGE | _WRITTEN)
    sunday: Mapped[bool] = flag("Sunday", False, uses=_PAGE | _WRITTEN)
    is_active: Mapped[bool] = flag("In use", True, uses=_PICKED, switches=True)


class RotaShift(Record):
    """Who is planned to work when."""

    __tablename__ = "rota_shifts"
    __table_args__ = (
        sa.CheckConstraint("ends_at > starts_at", name="ck_rota_shifts_times"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _own_right(
        "rota_shift",
        "Shift",
        steps(
            "status",
            start="draft",
            actions=(
                _step(
                    "publish",
                    "Publish",
                    "rota_shift",
                    "publish",
                    ("draft",),
                    "published",
                    by_rule=True,
                    bulk=True,
                    undone_by="cancel",
                    # a shift the ending dropped, planned again as published
                    follows=("ending_moved",),
                ),
                lets_go(
                    _step(
                        "cancel",
                        "Cancel",
                        "rota_shift",
                        "publish",
                        ("draft", "published"),
                        "cancelled",
                        bulk=True,
                        undone_by="can't be undone, because a new shift is planned "
                        "instead",
                    )
                ),
                # the person's own press, from My shifts; on the shift for who
                # may make a swap by hand. The colleague is typed: nobody gets a
                # list of colleagues by it
                _step(
                    "ask_swap",
                    "Ask to swap",
                    "rota_swap",
                    "change",
                    ("published",),
                    "",
                    ask={"colleague": text("Colleague's e-mail", 254)},
                    undone_by="can't be undone, because a swap that isn't wanted is "
                    "refused by who decides swaps",
                ),
            ),
        ),
        "starts_at",
        ends=kept("A shift is cancelled; it stays."),
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=("starts_at", "ends_at", "status"),
                only={"status": ("published", "cancelled"), "was_published": (True,)},
                actions=("ask_swap",),
                named="My shifts",
            ),
        ),
    )

    employee_id: Mapped[UUID] = link(
        "employee", "Staff member", uses=_PICKED | _WRITTEN
    )
    starts_at: Mapped[datetime] = moment("Starts", uses=_PICKED | _WRITTEN)
    ends_at: Mapped[datetime] = moment("Ends", uses=_PAGE | _WRITTEN)
    status: Mapped[str] = choice("Status", ShiftStatus, uses=_PICKED)
    #: Once published a shift stays in the person's view, also when cancelled.
    was_published: Mapped[bool] = flag("Published", False, uses=Use.PAGE)
    #: Cancelled because the employment ends before it: it comes back when the
    #: ending is moved past it or taken back.
    dropped_with_ending: Mapped[bool] = flag(
        "Dropped with the ending", False, uses=Use.PAGE
    )


class RotaSwap(Record):
    __tablename__ = "rota_swaps"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _own_right(
        "rota_swap",
        "Shift swap",
        steps(
            "status",
            start="asked",
            actions=(
                _step(
                    "approve",
                    "Approve",
                    "rota_swap",
                    "decide",
                    ("asked",),
                    "approved",
                    decides=True,
                    undone_by="can't be undone, because the shift is swapped back "
                    "with a new swap",
                ),
                lets_go(
                    _step(
                        "refuse",
                        "Refuse",
                        "rota_swap",
                        "decide",
                        ("asked",),
                        "refused",
                        decides=True,
                        undone_by="can't be undone, because a new swap is asked for "
                        "instead",
                    )
                ),
            ),
        ),
        "status",
        never_from_file="It asks a colleague to swap a shift.",
        made_by=("people.rota_shift.ask_swap",),
        ends=kept("A swap is approved or refused; it stays."),
    )

    shift_id: Mapped[UUID] = link("rota_shift", "Shift", uses=_ONCE)
    to_employee_id: Mapped[UUID] = link("employee", "To", uses=_ONCE)
    status: Mapped[str] = choice("Status", SwapStatus, uses=_PICKED)


class HandbookDocument(Record):
    __tablename__ = "handbook_documents"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "title", "edition", name="uq_handbook_edition"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _own_right(
        "handbook_document",
        "Handbook document",
        steps(
            "status",
            start="draft",
            actions=(
                _step(
                    "publish",
                    "Publish",
                    "handbook_document",
                    "publish",
                    ("draft",),
                    "published",
                    undone_by="withdraw",
                ),
                lets_go(
                    _step(
                        "withdraw",
                        "Withdraw",
                        "handbook_document",
                        "publish",
                        ("published",),
                        "withdrawn",
                        undone_by="can't be undone, because a withdrawn handbook is "
                        "published as a new edition",
                    )
                ),
            ),
        ),
        "title",
        ends=kept("A document is withdrawn; who read it stays."),
    )

    title: Mapped[str] = text("Title", 160, uses=_FOUND | _WRITTEN)
    edition: Mapped[str] = text("Edition", 40, uses=_PAGE | _WRITTEN)
    body: Mapped[str] = text("Text", uses=Use.PAGE | _WRITTEN)
    status: Mapped[str] = choice("Status", HandbookStatus, uses=_PICKED)


class HandbookAcknowledgement(Record):
    """That a person has read one edition. Written by the person's own command."""

    __tablename__ = "handbook_acknowledgements"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "document_id", "employee_id", name="uq_handbook_read"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "handbook_acknowledgement",
        "Handbook read",
        title="read_at",
        **_rights("handbook_acknowledgement"),
        ends=kept("A person's own yes to one edition."),
    )

    document_id: Mapped[UUID] = link("handbook_document", "Document", uses=_PICKED)
    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_PICKED)
    read_at: Mapped[datetime] = moment("Read", uses=_PAGE)


class DisciplineCase(Record):
    __tablename__ = "discipline_cases"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _own_right(
        "discipline_case",
        "Discipline case",
        steps(
            "status",
            start="draft",
            actions=(
                _step(
                    "open",
                    "Open to the person",
                    "discipline_case",
                    "decide",
                    ("draft",),
                    "opened",
                    undone_by="can't be undone, because the person has been told; "
                    "a case opened by mistake is decided with that said",
                ),
                _step(
                    "answer",
                    "Give my answer",
                    "discipline_case",
                    "answer",
                    ("opened",),
                    "answered",
                    ask={"reply": text("Your answer", 4000)},
                    undone_by="An answer given stays on the case.",
                ),
                _step(
                    "decide",
                    "Decide",
                    "discipline_case",
                    "decide",
                    ("opened", "answered"),
                    "decided",
                    ask={"decision": text("Decision", 1000)},
                    undone_by="withdraw_decision",
                ),
                lets_go(
                    _step(
                        "withdraw_decision",
                        "Withdraw the decision",
                        "discipline_case",
                        "decide",
                        ("decided", "closed"),
                        "withdrawn",
                        ask={
                            "grounds": helped(
                                text("Why it is withdrawn", 1000),
                                "The person reads this.",
                            )
                        },
                        undone_by="can't be undone, because the person is told it "
                        "is withdrawn; a new case is opened",
                    )
                ),
                lets_go(
                    _step(
                        "close",
                        "Close",
                        "discipline_case",
                        "decide",
                        ("decided",),
                        "closed",
                        undone_by="reopen",
                    )
                ),
                _step(
                    "reopen",
                    "Reopen",
                    "discipline_case",
                    "decide",
                    ("closed",),
                    "decided",
                    undone_by="close",
                ),
            ),
        ),
        "title",
        # evidence with the matter, until it is decided
        files=("draft", "opened", "answered"),
        unrecorded=("details", "outcome", "answer", "withdrawn_why"),
        never_out="About one person: seen on the case's own pages only",
        ends=kept("A case is closed, or its decision withdrawn; it stays."),
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "title",
                    "details",
                    "status",
                    "answer_by",
                    "answer",
                    "outcome",
                    "withdrawn_why",
                    "withdrawn_at",
                ),
                actions=("answer",),
                waits={"status": ("opened",)},
                waits_until="answer_by",
                # also while suspended: it is their say in their own case
                way_in=("answer",),
                only={
                    "status": (
                        "opened",
                        "answered",
                        "decided",
                        "closed",
                        "withdrawn",
                    )
                },
                named="My cases",
            ),
        ),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    title: Mapped[str] = text("Matter", 160, uses=_PAGE | _WRITTEN)
    details: Mapped[str] = helped(
        text("Details", 4000, uses=Use.PAGE | _WRITTEN),
        "The person reads this once the case is opened to them.",
    )
    outcome: Mapped[str | None] = text("Decision", 1000, uses=Use.PAGE)
    status: Mapped[str] = choice("Status", CaseStatus, uses=_PICKED)
    #: The person's own words, written by them alone and never changed.
    answer: Mapped[str | None] = text("Their answer", 4000, uses=Use.PAGE)
    opened_at: Mapped[datetime | None] = moment("Opened", uses=Use.PAGE)
    answered_at: Mapped[datetime | None] = moment("Answered", uses=Use.PAGE)
    #: The decision stays as it was written; this says it no longer stands.
    withdrawn_why: Mapped[str | None] = text("Why it is withdrawn", 1000, uses=Use.PAGE)
    withdrawn_at: Mapped[datetime | None] = moment("Withdrawn", uses=Use.PAGE)


class GrievanceStatus(StrEnum):
    DRAFT = "draft"
    RAISED = "raised"
    BEING_HANDLED = "being_handled"
    DECIDED = "decided"
    CLOSED = "closed"
    TAKEN_BACK = "taken_back"
    #: A draft its writer removed: seen by them (and every right) only.
    REMOVED = "removed"


_SENT = ("raised", "being_handled")


def _own_step(
    code: str, label: str, froms: tuple[str, ...], to: str, **more: Any
) -> Any:
    # the writer's own road asks no staff right; the step refuses anybody else
    return _step(code, label, "grievance", "answer", froms, to, **more)


def _handler_step(
    code: str, label: str, froms: tuple[str, ...], to: str, **more: Any
) -> Any:
    return _step(code, label, "grievance", "handle", froms, to, **more)


class Grievance(Record):
    """A person's grievance. Written as a draft, sent from its own page; who
    may know of it is `grievance.hidden_from`, on every road."""

    __tablename__ = "grievances"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _own_right(
        "grievance",
        "Grievance",
        steps(
            "status",
            start="draft",
            # entered by a handler for somebody suspended: sent from the start
            may_start=("raised",),
            actions=(
                _own_step(
                    "say_about",
                    "Say who it is about",
                    ("draft",),
                    "",
                    ask={
                        "about": Suggested(
                            "People who handle grievances it is about",
                            _about_choices,
                            many=True,
                            seen_only=True,
                        )
                    },
                    undone_by="Change it again before sending.",
                ),
                _own_step(
                    "send",
                    "Send",
                    ("draft",),
                    "raised",
                    ask={
                        "to": Suggested(
                            "Who will be able to read it",
                            _send_choices,
                            seen_only=True,
                        )
                    },
                    undone_by="can't be undone, because it has been read; it can "
                    "be taken back",
                ),
                _own_step(
                    "remove",
                    "Remove this draft",
                    ("draft",),
                    "removed",
                    undone_by="restore",
                ),
                _own_step(
                    "restore",
                    "Bring the draft back",
                    ("removed",),
                    "draft",
                    undone_by="remove",
                ),
                lets_go(
                    _own_step(
                        "take_back",
                        "Take back",
                        _SENT,
                        "taken_back",
                        undone_by="can't be undone; write a new one",
                    )
                ),
                _handler_step(
                    "take",
                    "Start handling",
                    ("raised",),
                    "being_handled",
                    undone_by="It stays being handled.",
                ),
                _handler_step(
                    "link_person",
                    "Say who it is about",
                    _SENT,
                    "",
                    ask={"person": link("employee", "Staff member")},
                    undone_by="can't be undone: they are shut out for good",
                ),
                _handler_step(
                    "give",
                    "Give to another handler",
                    (*_SENT, "decided", "closed"),
                    "",
                    ask={"handler": Suggested("Handler", _give_choices)},
                    undone_by="can't be undone, because they may have read it",
                ),
                _handler_step(
                    "note",
                    "Add a note",
                    (*_SENT, "decided"),
                    "",
                    ask={"note": text("Note", 2000)},
                    undone_by="A note stays on the case.",
                ),
                _handler_step(
                    "decide",
                    "Decide",
                    ("being_handled",),
                    "decided",
                    ask={"outcome": text("Decision", 2000)},
                    undone_by="can't be undone, because the person is shown it",
                ),
                lets_go(
                    _handler_step(
                        "close", "Close", ("decided",), "closed", undone_by="reopen"
                    )
                ),
                _handler_step(
                    "reopen",
                    "Reopen",
                    ("closed",),
                    "being_handled",
                    reason=True,
                    undone_by="Decide and close it again.",
                ),
            ),
        ),
        "matter",
        made_by=("dotmac_people.grievance:_made",),
        unrecorded=("about_words", "happened", "notes", "decision", "entered_why"),
        never_out="Private: seen on the grievance's own pages only",
        ends=kept("A grievance is kept."),
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "matter",
                    "about_words",
                    "happened",
                    "status",
                    "decision",
                    "sent_at",
                    "decided_at",
                ),
                creates=("matter", "about_words", "happened"),
                changes=("matter", "about_words", "happened"),
                actions=("say_about", "send", "remove", "restore", "take_back"),
                # a suspended person may still take their own back
                way_in=("take_back",),
                attaches=("draft", "raised"),
                named="My grievances",
            ),
        ),
    )

    employee_id: Mapped[UUID] = link("employee", "Raised by", uses=_ONCE)
    #: Chosen from the company's list; never the person's own words.
    matter: Mapped[str] = text("Matter", 120, uses=_PAGE | _WRITTEN)
    #: Typed; matched against nothing on the screen.
    about_words: Mapped[str | None] = text(
        "Who it is about, if anybody", 160, uses=Use.PAGE | _WRITTEN
    )
    happened: Mapped[str] = text("What happened", 4000, uses=Use.PAGE | _WRITTEN)
    status: Mapped[str] = choice("Status", GrievanceStatus, uses=_PICKED)
    decision: Mapped[str | None] = text("Decision", 2000, uses=Use.PAGE)
    notes: Mapped[str | None] = text("Handlers' notes", 20000, uses=Use.PAGE)
    sent_at: Mapped[datetime | None] = moment("Sent", uses=_PAGE)
    decided_at: Mapped[datetime | None] = moment("Decided", uses=Use.PAGE)
    #: Why a handler entered it for somebody suspended.
    entered_why: Mapped[str | None] = text(
        "Why it was entered for them", 500, uses=Use.PAGE
    )


class GrievancePerson(Base):
    """Who may read one grievance (``reader``) and who never may (``shut``),
    by staff record. No page lists this table and no road writes it but
    `grievance`. No key to the staff table, so no preview counts its rows."""

    __tablename__ = "grievance_people"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_grievance_people_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "grievance_id",
            "employee_id",
            "role",
            name="uq_grievance_people_once",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "grievance_id"],
            [f"{SCHEMA}.grievances.tenant_id", f"{SCHEMA}.grievances.id"],
            name="fk_grievance_people_grievance_id",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_grievance_people_tenant",
        ),
    )
    grievance_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: ``reader`` or ``shut``.
    role: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    #: For ``shut``: ``ticked``, ``named`` or ``linked``.
    why: Mapped[str] = mapped_column(sa.String(8), nullable=False, default="")
    added_by_party_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


say(
    GrievancePerson,
    read=("people.grievance.handle",),
    written_by=(
        "dotmac_people.grievance:_add",
        "dotmac_people.grievance:say_about",
    ),
    sees="who the grievance's own rule shows it to",
    goes="the people the complainant ticked to keep out, when they tick again",
)


class EventStatus(StrEnum):
    PLANNED = "planned"
    CANCELLED = "cancelled"


class InvitationStatus(StrEnum):
    INVITED = "invited"
    YES = "yes"
    NO = "no"


class CompanyEvent(Record):
    """Something in the company calendar that people are invited to. Never
    changed: it is called off and made anew, so an invitation stays true."""

    __tablename__ = "company_events"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _own_right(
        "company_event",
        "Company event",
        steps(
            "status",
            start="planned",
            actions=(
                _step(
                    "cancel",
                    "Call off",
                    "company_event",
                    "change",
                    ("planned",),
                    "cancelled",
                    undone_by="A called-off event is made anew.",
                ),
            ),
        ),
        "title",
        ends=kept("An event is cancelled; it stays."),
    )

    title: Mapped[str] = text("What", 160, uses=_FOUND | Use.CREATE)
    on_day: Mapped[date] = day("Day", uses=_PICKED | Use.CREATE)
    time_of_day: Mapped[str | None] = text("Time", 40, uses=_PAGE | Use.CREATE)
    venue: Mapped[str | None] = text("Where", 160, uses=_PAGE | Use.CREATE)
    details: Mapped[str | None] = text("Details", 2000, uses=Use.PAGE | Use.CREATE)
    status: Mapped[str] = choice("Status", EventStatus, uses=_PICKED)


class EventInvitation(Record):
    """One person's invitation and their answer. Written by inviting only."""

    __tablename__ = "event_invitations"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "event_id", "employee_id", name="uq_event_invitee"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _own_right(
        "event_invitation",
        "Event invitation",
        steps(
            "status",
            start="invited",
            actions=(
                _step(
                    "say_yes",
                    "I will come",
                    "event_invitation",
                    "answer",
                    ("invited", "no"),
                    "yes",
                    undone_by="say_no",
                ),
                _step(
                    "say_no",
                    "I will not come",
                    "event_invitation",
                    "answer",
                    ("invited", "yes"),
                    "no",
                    undone_by="say_yes",
                ),
            ),
        ),
        "title",
        ends=kept("Who was invited and what they answered."),
        shown=(
            shown_to(
                STAFF,
                account="employee_id",
                fields=(
                    "title",
                    "on_day",
                    "time_of_day",
                    "venue",
                    "status",
                    "called_off",
                    "reply_by",
                ),
                actions=("say_yes", "say_no"),
                waits_until="reply_by",
                named="My invitations",
            ),
        ),
    )

    event_id: Mapped[UUID] = link("company_event", "Event", uses=_PICKED)
    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_PICKED)
    title: Mapped[str] = text("What", 160, uses=_PAGE)
    on_day: Mapped[date] = day("Day", uses=_PICKED)
    time_of_day: Mapped[str | None] = text("Time", 40, uses=_PAGE)
    venue: Mapped[str | None] = text("Where", 160, uses=_PAGE)
    status: Mapped[str] = choice("Answer", InvitationStatus, uses=_PICKED)
    called_off: Mapped[bool] = flag("Called off", False, uses=_PICKED)


class WorkPlace(Record):
    """Where people work: a name and its point on the map."""

    __tablename__ = "work_places"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _plain(
        "work_place",
        "Work place",
        **_rights("work_place"),
        ends="active",
    )

    name: Mapped[str] = text("Name", 160, uses=_FOUND | _WRITTEN)
    position: Mapped[str | None] = position_field("Map point", uses=_PAGE | _WRITTEN)
    active: Mapped[bool] = flag("Active", True, uses=_PICKED | _WRITTEN)


class DescriptionStatus(StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"
    REPLACED = "replaced"


class JobDescription(Record):
    """What a job title asks, by edition. A published one is never rewritten."""

    __tablename__ = "job_descriptions"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "designation_id", "edition", name="uq_job_description_edition"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _own_right(
        "job_description",
        "Job description",
        steps(
            "status",
            start="draft",
            actions=(
                _step(
                    "publish",
                    "Publish",
                    "job_description",
                    "publish",
                    ("draft",),
                    "published",
                    undone_by="A new edition replaces it.",
                ),
            ),
        ),
        "edition",
        ends=kept("A newer edition replaces one; none is removed."),
    )

    designation_id: Mapped[UUID] = link("job_title", "Job title", uses=_ONCE)
    edition: Mapped[str] = text("Edition", 40, uses=_PAGE | _WRITTEN)
    body: Mapped[str] = text("Text", uses=Use.PAGE | _WRITTEN)
    status: Mapped[str] = choice("Status", DescriptionStatus, uses=_PICKED)


class JobDescriptionRead(Record):
    """That a person has read one edition (read, not agreed). Written by their own
    command."""

    __tablename__ = "job_description_reads"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "description_id",
            "employee_id",
            name="uq_job_description_read",
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "job_description_read",
        "Job description read",
        title="read_at",
        **_rights("job_description_read"),
        ends=kept("A person's own yes to one edition."),
    )

    description_id: Mapped[UUID] = link(
        "job_description", "Job description", uses=_PICKED
    )
    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_PICKED)
    read_at: Mapped[datetime] = moment("Read", uses=_PAGE)


class Competency(Record):
    __tablename__ = "competencies"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "name", name="uq_competencies_name"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "competency",
        "Competency",
        **_rights("competency"),
        ends="active",
    )

    name: Mapped[str] = text("Name", 160, uses=_FOUND | _WRITTEN)
    description: Mapped[str | None] = text(
        "Description", 1000, uses=Use.PAGE | _WRITTEN
    )
    active: Mapped[bool] = flag("Active", True, uses=_PICKED | _WRITTEN)


class RoleCompetency(Record):
    """What a job title asks of whoever holds it."""

    __tablename__ = "role_competencies"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "designation_id",
            "competency_id",
            name="uq_role_competency",
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "role_competency",
        "Competency of a job title",
        title="competency_id",
        **_rights("role_competency"),
        ends="ended_on",
    )

    designation_id: Mapped[UUID] = link("job_title", "Job title", uses=_ONCE)
    competency_id: Mapped[UUID] = link("competency", "Competency", uses=_ONCE)
    ended_on: Mapped[date | None] = day("No longer asked", uses=_PAGE | _WRITTEN)


class PersonCompetency(Record):
    """That a person has a competency: held or not, with its proof. No level."""

    __tablename__ = "person_competencies"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _plain(
        "person_competency",
        "Competency of a person",
        title="proof",
        files=True,
        **_rights("person_competency"),
        ends="ended_on",
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    competency_id: Mapped[UUID] = link("competency", "Competency", uses=_ONCE)
    proof: Mapped[str] = text("Proof", 400, uses=_PAGE | _WRITTEN)
    ends_on: Mapped[date | None] = day("Valid until", uses=_PICKED | _WRITTEN)
    ended_on: Mapped[date | None] = day("Ended", uses=_PAGE | _WRITTEN)


class OpeningStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    ON_HOLD = "on_hold"
    CLOSED = "closed"
    FILLED = "filled"
    CANCELLED = "cancelled"


class ApplicationStatus(StrEnum):
    NEW = "new"
    SHORTLISTED = "shortlisted"
    INTERVIEW = "interview"
    CHOSEN = "chosen"
    HIRED = "hired"
    NOT_TAKEN = "not_taken"
    WITHDRAWN = "withdrawn"


class InterviewStatus(StrEnum):
    PLANNED = "planned"
    HELD = "held"
    CANCELLED = "cancelled"


class Answer(StrEnum):
    """An interviewer's own word. Never added up, averaged or ranked."""

    YES = "yes"
    NO = "no"
    NOT_SURE = "not_sure"


def _move(
    kind: str,
    code: str,
    label: str,
    from_states: tuple[str, ...],
    to: str,
    undone: str,
    **more: Any,
) -> Any:
    """Each recruiting kind has its own rights. None of them shows anything by
    itself: a person sees the openings they recruit for."""
    return action(
        code,
        label,
        right=f"people.{kind}.change",
        from_states=from_states,
        to=to,
        undone_by=undone,
        **more,
    )


_ANEW = "can't be undone, because a new opening is made instead"
_ENTERED = "can't be undone, because the application is entered anew"


class JobOpening(Record):
    """A job somebody is wanted for. ``kept_until`` is fixed when it closes:
    after that day nobody who recruits sees it or its applications."""

    __tablename__ = "job_openings"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = declare_kind(
        "job_opening",
        "Job opening",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                _move(
                    "job_opening", "open", "Open", ("draft", "on_hold"), "open", "hold"
                ),
                _move(
                    "job_opening", "hold", "Put on hold", ("open",), "on_hold", "open"
                ),
                _move(
                    "job_opening",
                    "close",
                    "Close",
                    ("open", "on_hold"),
                    "closed",
                    _ANEW,
                    follows=("closing_day_past",),
                ),
                _move(
                    "job_opening",
                    "fill",
                    "Filled",
                    ("open", "on_hold"),
                    "filled",
                    _ANEW,
                ),
                _move(
                    "job_opening",
                    "cancel",
                    "Cancel",
                    ("draft", "open", "on_hold"),
                    "cancelled",
                    _ANEW,
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        **_rights("job_opening"),
        ends=kept("An opening is closed, filled or cancelled; it stays."),
    )

    title: Mapped[str] = text("Job", 160, uses=_FOUND | _WRITTEN)
    designation_id: Mapped[UUID | None] = link("job_title", "Job title", uses=_ONCE)
    department_id: Mapped[UUID | None] = link(
        "staff_department", "Department", uses=_ONCE
    )
    place: Mapped[str | None] = text("Place", 160, uses=_PAGE | _WRITTEN)
    body: Mapped[str | None] = text("Text", uses=Use.PAGE | _WRITTEN)
    places: Mapped[int] = whole("Places to fill", minimum=1, uses=_PAGE | _WRITTEN)
    closes_on: Mapped[date | None] = day("Closing day", uses=_PICKED | _WRITTEN)
    status: Mapped[str] = choice("Status", OpeningStatus, uses=_PICKED)
    kept_until: Mapped[date | None] = day("Applications seen until", uses=_PAGE)
    questions: Mapped[str | None] = helped(
        text("Questions for applicants", uses=Use.PAGE | _WRITTEN),
        "One a line, at most five. Do not ask birth date, health or religion.",
    )
    public: Mapped[bool] = flag("On the public page", False, uses=_PICKED)
    not_kept: Mapped[int | None] = whole(
        "Applications not kept, over a limit", minimum=0, uses=Use.PAGE
    )


class OpeningRecruiter(Record):
    __tablename__ = "opening_recruiters"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "opening_id", "employee_id", name="uq_opening_recruiter"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = declare_kind(
        "opening_recruiter",
        "Recruiter",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="created_on",
        ends="ended_on",
        **_rights("opening_recruiter"),
        never_from_file="It lets a person see the applications for a job.",
    )

    opening_id: Mapped[UUID] = link("job_opening", "Job opening", uses=_ONCE)
    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    created_on: Mapped[date] = day("From", uses=_PAGE | Use.CREATE)
    ended_on: Mapped[date | None] = day("Ended", uses=_PAGE | _WRITTEN)


class JobApplication(Record):
    """Somebody who asks to be taken on. The history says that their details
    changed, never what they are; they are never taken out in a file."""

    __tablename__ = "job_applications"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = declare_kind(
        "job_application",
        "Application",
        lifecycle=steps(
            "status",
            start="new",
            actions=(
                _move(
                    "job_application",
                    "shortlist",
                    "Shortlist",
                    ("new",),
                    "shortlisted",
                    _ENTERED,
                ),
                _move(
                    "job_application",
                    "interview",
                    "To interview",
                    ("shortlisted",),
                    "interview",
                    _ENTERED,
                ),
                _move(
                    "job_application",
                    "choose",
                    "Choose",
                    ("interview",),
                    "chosen",
                    _ENTERED,
                ),
                _move(
                    "job_application",
                    "not_taken",
                    "Not taken",
                    ("new", "shortlisted", "interview", "chosen"),
                    "not_taken",
                    _ENTERED,
                ),
                _move(
                    "job_application",
                    "withdraw",
                    "Withdrawn",
                    ("new", "shortlisted", "interview", "chosen"),
                    "withdrawn",
                    _ENTERED,
                    follows=("applicant_link",),
                ),
                # taken by the hire, never pressed
                _move(
                    "job_application",
                    "hired",
                    "Hired",
                    ("chosen",),
                    "hired",
                    "can't be undone, because a hire stays recorded",
                    follows=("offer_hired",),
                    job_only=True,
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        unrecorded=("name", "email", "phone", "letter", "answers"),
        files=("new", "shortlisted", "interview", "chosen"),
        no_export="Applicants' data is private",
        no_import="Applicants' data is private",
        ends=kept(
            "Withdrawn or not taken; after its time nobody who recruits sees it."
        ),
        staff_reads=True,
        **_rights("job_application"),
    )

    opening_id: Mapped[UUID] = link("job_opening", "Job opening", uses=_ONCE)
    #: Filled when the address is a staff member's: recruiters are told it is a
    #: colleague, and that person never finds this application.
    employee_id: Mapped[UUID | None] = link("employee", "Staff member", uses=_PAGE)
    name: Mapped[str] = text("Name", 160, uses=_FOUND | _WRITTEN)
    email: Mapped[str] = text("E-mail", 254, uses=_PAGE | Use.CREATE)
    phone: Mapped[str | None] = text("Phone", 40, uses=Use.PAGE | _WRITTEN)
    letter: Mapped[str | None] = text("Letter", uses=Use.PAGE | _WRITTEN)
    answers: Mapped[str | None] = text("Answers", uses=Use.PAGE)
    agreed_words: Mapped[str | None] = text("Words agreed to", uses=Use.PAGE)
    agreed_on: Mapped[date] = day("Agreed that we keep these", uses=_PAGE | Use.CREATE)
    agreed_days: Mapped[int] = whole("Days agreed", minimum=1, uses=_PAGE)
    #: Set when the opening closes; after this day only a super administrator
    #: finds it, and may list it by this day.
    seen_until: Mapped[date | None] = day("Seen until", uses=_PICKED)
    destroyed_on: Mapped[date | None] = day("Details destroyed", uses=_PAGE)
    status: Mapped[str] = choice("Status", ApplicationStatus, uses=_PICKED)


class Interview(Record):
    __tablename__ = "job_interviews"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = declare_kind(
        "interview",
        "Interview",
        lifecycle=steps(
            "status",
            start="planned",
            actions=(
                _move(
                    "interview",
                    "held",
                    "Held",
                    ("planned",),
                    "held",
                    "can't be undone, because a new one is planned instead",
                ),
                _move(
                    "interview",
                    "call_off",
                    "Call off",
                    ("planned",),
                    "cancelled",
                    "can't be undone, because a new one is planned instead",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="on_day",
        staff_reads=True,
        no_export="Applicants' data is private",
        no_import="Applicants' data is private",
        **_rights("interview"),
        ends=kept("An interview is held or called off; it stays."),
    )

    application_id: Mapped[UUID] = link("job_application", "Application", uses=_ONCE)
    on_day: Mapped[date] = day("Day", uses=_PICKED | _WRITTEN)
    time_of_day: Mapped[str | None] = text("Time", 40, uses=_PAGE | _WRITTEN)
    venue: Mapped[str | None] = text("Where", 160, uses=_PAGE | _WRITTEN)
    status: Mapped[str] = choice("Status", InterviewStatus, uses=_PICKED)


class Interviewer(Record):
    """One interviewer of one interview, with their own note. Only they write
    it, and they read the others' once theirs is written."""

    __tablename__ = "job_interviewers"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "interview_id", "employee_id", name="uq_job_interviewer"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = declare_kind(
        "interviewer",
        "Interviewer",
        lifecycle=none("a note or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="asked_on",
        unrecorded=("note", "answer"),
        ends=kept("Who interviewed stays with the interview."),
        staff_reads=True,
        no_export="Applicants' data is private",
        no_import="Applicants' data is private",
        **_rights("interviewer"),
    )

    interview_id: Mapped[UUID] = link("interview", "Interview", uses=_ONCE)
    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_ONCE)
    asked_on: Mapped[date] = day("Asked on", uses=_PAGE | Use.CREATE)
    note: Mapped[str | None] = text("Note", uses=Use.PAGE)
    answer: Mapped[str | None] = choice("Answer", Answer, uses=_PAGE)


class OfferStatus(StrEnum):
    DRAFT = "draft"
    SENT = "sent"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"
    EXPIRED = "expired"


class JobOffer(Record):
    """What is offered to a chosen applicant. Fixed once it has left draft. The
    applicant answers outside the system; staff record what they said."""

    __tablename__ = "job_offers"
    __table_args__ = (
        sa.CheckConstraint(
            "ends_on IS NULL OR ends_on >= starts_on", name="ck_job_offers_ends"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = declare_kind(
        "job_offer",
        "Job offer",
        lifecycle=steps(
            "status",
            start="draft",
            actions=(
                _move(
                    "job_offer",
                    "send",
                    "Given to the applicant",
                    ("draft",),
                    "sent",
                    "withdraw",
                ),
                _move(
                    "job_offer",
                    "accept",
                    "Applicant said yes",
                    ("sent",),
                    "accepted",
                    "withdraw",
                    follows=("applicant_link",),
                ),
                _move(
                    "job_offer",
                    "decline",
                    "Applicant said no",
                    ("sent",),
                    "declined",
                    "can't be undone, because a new offer is made instead",
                    follows=("applicant_link",),
                ),
                _move(
                    "job_offer",
                    "withdraw",
                    "Withdraw",
                    ("draft", "sent", "accepted"),
                    "withdrawn",
                    "can't be undone, because a new offer is made instead",
                    follows=("applicant_link",),
                ),
                _move(
                    "job_offer",
                    "expire",
                    "Expired",
                    ("sent",),
                    "expired",
                    "can't be undone, because a new offer is made instead",
                    follows=("answer_day_past",),
                    job_only=True,
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="starts_on",
        unrecorded=("pay", "terms"),
        no_export="Applicants' data is private",
        no_import="Applicants' data is private",
        ends=kept("An offer made stays with the application."),
        **_rights("job_offer"),
    )

    application_id: Mapped[UUID] = link("job_application", "Application", uses=_ONCE)
    designation_id: Mapped[UUID | None] = link(
        "job_title", "Job title", uses=_PICKED | _WRITTEN
    )
    employment_type_id: Mapped[UUID | None] = link(
        "employment_type", "Employment type", uses=_PICKED | _WRITTEN
    )
    starts_on: Mapped[date] = day("Start day", uses=_PICKED | _WRITTEN)
    ends_on: Mapped[date | None] = day("Contract ends", uses=_PAGE | _WRITTEN)
    notice_days: Mapped[int | None] = whole(
        "Notice days", minimum=0, uses=_PAGE | _WRITTEN
    )
    pay: Mapped[str | None] = text("Pay offered", 160, uses=Use.PAGE | _WRITTEN)
    terms: Mapped[str | None] = text("Terms", uses=Use.PAGE | _WRITTEN)
    valid_until: Mapped[date | None] = day("Answer by", uses=_PICKED | _WRITTEN)
    status: Mapped[str] = choice("Status", OfferStatus, uses=_PICKED)
    answered_on: Mapped[date | None] = day("Answered on", uses=_PAGE)
    employee_id: Mapped[UUID | None] = link("employee", "Hired as", uses=_PAGE)


class JobRole(Record):
    """A role proposed to whoever holds a job title. It gives nothing by itself."""

    __tablename__ = "job_roles"
    __table_args__ = (
        sa.Index(
            "uq_job_role",
            "tenant_id",
            "designation_id",
            "role",
            unique=True,
            postgresql_where=sa.text("ended_on IS NULL"),
            sqlite_where=sa.text("ended_on IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "job_role",
        "Role of a job title",
        title="role",
        ends="ended_on",
        **_rights("job_role"),
        never_from_file=(
            "It says which access a job gives: set on the job title's page."
        ),
    )

    designation_id: Mapped[UUID] = link("job_title", "Job title", uses=_ONCE)
    role: Mapped[str] = text("Role", 80, uses=_PAGE)
    ended_on: Mapped[date | None] = day("Ended", uses=_PAGE | _WRITTEN)


class RoleConfirmation(Record):
    """A role somebody with the right confirmed before the start day. It gives
    nothing: the people job gives it on that day, after checking again. Only
    "Set up account" writes one."""

    __tablename__ = "role_confirmations"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _plain(
        "role_confirmation",
        "Role confirmed ahead",
        title="role",
        ends=kept("What was confirmed stays said."),
        no_import="Only Set up account confirms a role",
        **_rights("role_confirmation"),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_PICKED)
    role: Mapped[str] = text("Role", 80, uses=_PAGE)
    confirmed_by: Mapped[UUID] = reference(
        "Confirmed by", why="who did it, kept as history"
    )
    confirmed_on: Mapped[date] = day("Confirmed on", uses=_PAGE)
    given_on: Mapped[date | None] = day("Given on", uses=_PAGE)
    withdrawn_on: Mapped[date | None] = day("Taken back on", uses=_PAGE)
    not_given: Mapped[str | None] = text("Why not given", 200, uses=_PAGE)


class NumberChange(Record):
    """A person's own change to one of their numbers, waiting for HR."""

    __tablename__ = "number_changes"
    __table_args__ = (
        sa.Index(
            "uq_number_change_waiting",
            "tenant_id",
            "employee_id",
            "which",
            unique=True,
            postgresql_where=sa.text("status = 'asked'"),
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _own_right(
        "number_change",
        "Change of a private number",
        steps(
            "status",
            start="asked",
            actions=(
                _step(
                    "agree",
                    "Agree",
                    "number_change",
                    "decide",
                    ("asked",),
                    "agreed",
                    decides=True,
                    undone_by=(
                        "can't be undone, because a new change of the number "
                        "is asked for instead"
                    ),
                ),
                lets_go(
                    _step(
                        "refuse",
                        "Refuse",
                        "number_change",
                        "decide",
                        ("asked",),
                        "refused",
                        reason=True,
                        decides=True,
                        follows=("given_again",),
                        undone_by="can't be undone, because the person gives it again",
                    )
                ),
            ),
        ),
        "which",
        ends=kept("It says who changed a number and who agreed."),
    )

    employee_id: Mapped[UUID] = link("employee", "Staff member", uses=_PICKED)
    which: Mapped[str] = choice("Which number", PrivateNumber, uses=_PICKED)
    new_secret_sealed: Mapped[Any] = secret(
        "New number", changed="new_changed", show="people.private.show"
    )
    new_changed: Mapped[datetime | None] = moment("Given", uses=_PAGE)
    status: Mapped[str] = choice("Status", NumberChangeStatus, uses=_PICKED)
    refusal: Mapped[str | None] = text("Why refused", 400, uses=Use.PAGE)
    decided_by: Mapped[UUID | None] = reference(
        "Decided by", why="who did it, kept as history"
    )
    decided_at: Mapped[datetime | None] = moment("Decided", uses=_PAGE)


#: Tables of this design, in the order they are made.
NEW_MODELS: tuple[type, ...] = (
    Grade,
    LeaveType,
    EmploymentContract,
    EmploymentPeriod,
    EmployeePrivate,
    LeaveRequest,
    LeaveMovement,
    AttendanceDay,
    AttendanceCorrection,
    Dependant,
    Qualification,
    RequiredCourse,
    Suspension,
    HourRate,
    StaffChange,
    AbsenceProposal,
    RotaPattern,
    RotaShift,
    RotaSwap,
    HandbookDocument,
    HandbookAcknowledgement,
    DisciplineCase,
    Grievance,
    LeavingNotice,
    CompanyEvent,
    EventInvitation,
    WorkPlace,
    JobDescription,
    JobDescriptionRead,
    Competency,
    RoleCompetency,
    PersonCompetency,
    JobOpening,
    OpeningRecruiter,
    JobApplication,
    Interview,
    Interviewer,
    LeaveEncashment,
    JobOffer,
    JobRole,
    RoleConfirmation,
    NumberChange,
)

register_tables(*NEW_MODELS, GrievancePerson)
importlib.import_module("dotmac_people.names")  # keeps staff names


# Ids that are no key in the database, and what each one is.
for _owner, _column, _said in (
    (
        GrievancePerson,
        "added_by_party_id",
        reference(
            "Added by",
            why="Who added the name.",
        ),
    ),
    (
        Suspension,
        "lifted_by",
        reference(
            "Lifted by",
            why=(
                "Who lifted the suspension; where the end of the employment ended "
                "it, who ordered that end."
            ),
        ),
    ),
    (
        Suspension,
        "hold_id",
        reference(
            "Sign-in hold",
            why="The hold on the person's sign-in that this suspension placed.",
        ),
    ),
):
    _owner.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "NEW_MODELS",
    "AttendanceAsk",
    "AttendanceCorrection",
    "AttendanceDay",
    "Attended",
    "Cause",
    "CorrectionStatus",
    "EmployeePrivate",
    "EmploymentContract",
    "Dependant",
    "EmploymentPeriod",
    "Ending",
    "Giver",
    "Grade",
    "Grievance",
    "GrievancePerson",
    "GrievanceStatus",
    "LeaveMovement",
    "LeaveRequest",
    "LeaveStatus",
    "LeaveType",
    "LeavingNotice",
    "NumberChange",
    "Qualification",
    "RequiredCourse",
    "Suspension",
    "NotedBy",
]


# what a merge and a retiring do with each column that may name a person
says(
    AttendanceCorrection.asked_party_id,
    moves(
        "attendance correction waiting for them",
        "status = 'submitted'",
        in_merge="status = 'submitted'",
    ),
)
says(
    LeaveRequest.asked_party_id,
    moves(
        "leave request waiting for them",
        "status = 'submitted'",
        in_merge="status = 'submitted'",
    ),
)
says(Qualification.subject, ignored("words, not a person"))
