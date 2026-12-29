"""The six-table tenant employment-directory persistence contract."""

from __future__ import annotations

from datetime import date, datetime
from typing import cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, says
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_people.contracts import (
    AssignmentType,
    EmployeeStatus,
    Standing,
    VacancyRoutingPolicy,
)

SCHEMA = module_schema("people")


class Department(Base, TimestampMixin):
    __tablename__ = "departments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_departments_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_departments_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [f"{SCHEMA}.departments.tenant_id", f"{SCHEMA}.departments.id"],
            ondelete="RESTRICT",
            name="fk_departments_tenant_parent",
        ),
        Index("ix_departments_tenant_parent", "tenant_id", "parent_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class Designation(Base, TimestampMixin):
    __tablename__ = "designations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_designations_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_designations_tenant_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: One of the groups a regulator's return counts staff by (a setting).
    return_group: Mapped[str | None] = mapped_column(String(40), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class EmploymentType(Base, TimestampMixin):
    __tablename__ = "employment_types"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_employment_types_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_employment_types_tenant_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class Employee(Base, TimestampMixin):
    __tablename__ = "employees"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_employees_tenant_id_id"),
        UniqueConstraint("tenant_id", "party_id", name="uq_employees_tenant_party"),
        UniqueConstraint("tenant_id", "employee_code", name="uq_employees_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="RESTRICT",
            name="fk_employees_tenant_party",
        ),
        ForeignKeyConstraint(
            ["party_id"],
            ["party_persons.party_id"],
            ondelete="RESTRICT",
            name="fk_employees_party_person",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "department_id"],
            [f"{SCHEMA}.departments.tenant_id", f"{SCHEMA}.departments.id"],
            ondelete="RESTRICT",
            name="fk_employees_tenant_department",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "designation_id"],
            [f"{SCHEMA}.designations.tenant_id", f"{SCHEMA}.designations.id"],
            ondelete="RESTRICT",
            name="fk_employees_tenant_designation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employment_type_id"],
            [
                f"{SCHEMA}.employment_types.tenant_id",
                f"{SCHEMA}.employment_types.id",
            ],
            ondelete="RESTRICT",
            name="fk_employees_tenant_employment_type",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "grade_id"],
            [f"{SCHEMA}.grades.tenant_id", f"{SCHEMA}.grades.id"],
            ondelete="RESTRICT",
            name="fk_employees_grade",
        ),
        Index("ix_employees_grade", "tenant_id", "grade_id"),
        ForeignKeyConstraint(
            ["tenant_id", "work_place_id"],
            [f"{SCHEMA}.work_places.tenant_id", f"{SCHEMA}.work_places.id"],
            ondelete="RESTRICT",
            name="fk_employees_work_place",
        ),
        CheckConstraint(
            # the day before: somebody hired who never started
            "date_of_leaving IS NULL OR date_of_leaving >= date_of_joining - 1",
            name="ck_employees_leaving_after_joining",
        ),
        Index("ix_employees_tenant_status", "tenant_id", "status"),
        Index("ix_employees_tenant_department", "tenant_id", "department_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    employee_code: Mapped[str] = mapped_column(String(30), nullable=False)
    department_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    designation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    employment_type_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    grade_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    work_place_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The person's name in Party, kept here so lists and pickers can show it.
    #: Written only by ``names``.
    employee_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    date_of_joining: Mapped[date] = mapped_column(Date, nullable=False)
    #: The person switched off that colleagues hear their dates.
    #: Where payslips go by e-mail, the address the employer newly recorded that
    #: the person has yet to confirm, and since when the first one stands.
    payslip_address: Mapped[str | None] = mapped_column(String(320))
    payslip_address_new: Mapped[str | None] = mapped_column(String(320))
    payslip_address_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: For somebody without a sign-in: the address whose confirmation link was
    #: answered. Nothing else is mailed to them.
    payslip_address_answered: Mapped[str | None] = mapped_column(String(320))
    #: Wrong tries at its links that somebody in HR has since forgiven.
    payslip_link_forgiven: Mapped[int] = mapped_column(
        sa.Integer, default=0, server_default=sa.text("0"), nullable=False
    )
    dates_quiet: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    date_of_leaving: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: Somebody who left and is to be taken on again on a later day. Until then
    #: nothing else on the record changes; the module's job takes them on.
    returns_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    returns_ordered_by: Mapped[UUID | None] = reference(
        "Return ordered by", why="who did it, kept until they are back"
    )
    probation_end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    confirmation_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[EmployeeStatus] = mapped_column(
        sa.Enum(
            EmployeeStatus,
            name="people_employee_status",
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
        default=EmployeeStatus.ACTIVE,
        server_default=EmployeeStatus.ACTIVE.value,
    )
    #: A word for people to read, never a truth to decide by: no right, rule,
    #: pay or line of leaders reads it. Status and days stay the only truth.
    #: Written only by ``staff_standing.follow_standing``.
    standing: Mapped[Standing] = mapped_column(
        sa.Enum(
            Standing,
            name="ck_employees_standing",
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
            length=11,
        ),
        nullable=False,
        default=Standing.NOT_STARTED,
        server_default=Standing.NOT_STARTED.value,
    )


def holds_post(day: date) -> sa.ColumnElement[bool]:
    """Still in the post on ``day``: leave is not leaving, and an ending ordered
    for later takes nothing from them until that day has passed."""
    return sa.or_(
        Employee.status.in_((EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE)),
        sa.and_(
            Employee.status.in_(
                (
                    EmployeeStatus.RESIGNED,
                    EmployeeStatus.TERMINATED,
                    EmployeeStatus.RETIRED,
                )
            ),
            Employee.date_of_leaving >= day,
        ),
    )


class Position(Base, TimestampMixin):
    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_positions_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_positions_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "department_id"],
            [f"{SCHEMA}.departments.tenant_id", f"{SCHEMA}.departments.id"],
            ondelete="RESTRICT",
            name="fk_positions_tenant_department",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "designation_id"],
            [f"{SCHEMA}.designations.tenant_id", f"{SCHEMA}.designations.id"],
            ondelete="RESTRICT",
            name="fk_positions_tenant_designation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [f"{SCHEMA}.positions.tenant_id", f"{SCHEMA}.positions.id"],
            ondelete="RESTRICT",
            name="fk_positions_tenant_parent",
        ),
        Index("ix_positions_tenant_parent", "tenant_id", "parent_id"),
        Index("ix_positions_tenant_department", "tenant_id", "department_id"),
        Index(
            "uq_positions_tenant_department_head",
            "tenant_id",
            "department_id",
            unique=True,
            postgresql_where=sa.text(
                "is_department_head AND is_active AND department_id IS NOT NULL"
            ),
            sqlite_where=sa.text(
                "is_department_head AND is_active AND department_id IS NOT NULL"
            ),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    department_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    designation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    parent_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    is_department_head: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    vacancy_routing_policy: Mapped[VacancyRoutingPolicy] = mapped_column(
        sa.Enum(
            VacancyRoutingPolicy,
            name="people_vacancy_routing_policy",
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
        default=VacancyRoutingPolicy.SKIP_UP,
        server_default=VacancyRoutingPolicy.SKIP_UP.value,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class PositionAssignment(Base, TimestampMixin):
    __tablename__ = "position_assignments"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_position_assignments_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            [f"{SCHEMA}.employees.tenant_id", f"{SCHEMA}.employees.id"],
            ondelete="RESTRICT",
            name="fk_position_assignments_tenant_employee",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            [f"{SCHEMA}.positions.tenant_id", f"{SCHEMA}.positions.id"],
            ondelete="RESTRICT",
            name="fk_position_assignments_tenant_position",
        ),
        CheckConstraint(
            "end_date IS NULL OR end_date >= start_date",
            name="ck_position_assignments_date_order",
        ),
        Index(
            "ix_position_assignments_tenant_employee_dates",
            "tenant_id",
            "employee_id",
            "start_date",
            "end_date",
        ),
        Index(
            "ix_position_assignments_tenant_position_dates",
            "tenant_id",
            "position_id",
            "start_date",
            "end_date",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    assignment_type: Mapped[AssignmentType] = mapped_column(
        sa.Enum(
            AssignmentType,
            name="people_assignment_type",
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class DateRun(Base, TimestampMixin):
    """The last day whose dated messages were raised: one row a company, so that
    a day the job was off is done when it runs again."""

    __tablename__ = "date_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_date_runs_tenant_id_id"),
        UniqueConstraint("tenant_id", name="uq_date_runs_tenant"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    done_on: Mapped[date] = mapped_column(Date, nullable=False)


class StaffShare(Base):
    """A staff member as another application may read it; ``id`` is the staff
    record's own."""

    __tablename__ = "staff_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_staff_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id, ondelete="CASCADE", name="fk_staff_shares_tenant"
        ),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    department: Mapped[str | None] = mapped_column(String(100))
    standing: Mapped[str] = mapped_column(String(12), nullable=False)
    period: Mapped[date | None] = mapped_column(Date)
    last_day: Mapped[date | None] = mapped_column(Date)
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class WorkMailbox(Base):
    """The work mailbox asked for one staff member. Never removed: an address
    once ours stays taken, also after its person left."""

    __tablename__ = "work_mailboxes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_work_mailboxes_id"),
        UniqueConstraint("tenant_id", "employee_id", name="uq_work_mailbox_person"),
        UniqueConstraint("tenant_id", "address", name="uq_work_mailbox_address"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            [f"{SCHEMA}.employees.tenant_id", f"{SCHEMA}.employees.id"],
            ondelete="RESTRICT",
            name="fk_work_mailboxes_employee",
        ),
        CheckConstraint(
            "state IN ('asked', 'made', 'choose', 'closing', 'closed', 'not_closed')",
            name="ck_work_mailboxes_state",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_work_mailboxes_tenant",
        ),
        nullable=False,
    )
    employee_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    address: Mapped[str | None] = mapped_column(String(254))
    #: Where the first password's link goes, as given at hiring.
    private_address: Mapped[str | None] = mapped_column(String(254))
    #: Who hired or last decided: a link with a code is made by a person.
    asked_by: Mapped[UUID | None] = mapped_column(Uuid())
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    #: The first password's link: "", link_sent, asked, set, unsure or refused.
    link: Mapped[str] = mapped_column(String(12), nullable=False, default="")
    #: The server answered that it made it.
    box_made: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The integrator's operation that is running, and its kind.
    operation: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    operation_ref: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    link_ref: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    #: A code of why it stands as it does; never a server's text.
    said: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    try_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


TENANT_TABLES: tuple[str, ...] = (
    "work_mailboxes",
    "staff_shares",
    "employees",
    "departments",
    "designations",
    "employment_types",
    "positions",
    "position_assignments",
    "date_runs",
    "grievance_people",
)


_TABLE_BY_NAME: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        Employee,
        Department,
        Designation,
        EmploymentType,
        Position,
        PositionAssignment,
        DateRun,
        StaffShare,
        WorkMailbox,
    )
}


def register_tables(*tables: type) -> None:
    """The module's later tables (``records``), for :func:`metadata_table`."""
    for model in tables:
        table = cast(sa.Table, getattr(model, "__table__"))  # noqa: B009
        _TABLE_BY_NAME[table.name] = table


def metadata_table(table_name: str) -> sa.Table:
    """Return one declared table; used by assembly/catalogue gates."""
    return _TABLE_BY_NAME[table_name]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        WorkMailbox,
        "asked_by",
        reference(
            "Asked by",
            why=(
                "Who last asked for a mailbox step; a later job makes the link and "
                "contact in their name."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "DateRun",
    "Department",
    "Designation",
    "Employee",
    "EmploymentType",
    "Position",
    "PositionAssignment",
    "StaffShare",
    "WorkMailbox",
    "metadata_table",
    "register_tables",
]


# who these name when two are put together or one is retired (party_held)
says(
    Employee.party_id,
    holds(
        "staff record",
        "status NOT IN ('RESIGNED', 'TERMINATED', 'RETIRED')",
        merge_any=True,
    ),
)
