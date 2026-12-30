"""pe_0002_contracts_leave_attendance: contracts, leave, attendance and what
is private about staff.

Every table is the company's own rows under forced row security. A leave
movement is added and never changed: the database gives no right to. The
directory's six tables are not touched.

Revision ID: pe_0002_staff_leave
Revises: pe_0001_people_directory
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0002_staff_leave"
down_revision = "pe_0001_people_directory"
branch_labels = None

REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "app_key_guard.v1",
)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "grades",
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_grades_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_grades_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_grades_tenant_id_id"),
        schema="mod_people",
    )
    op.create_table(
        "leave_types",
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("days_a_year", sa.Integer(), nullable=True),
        sa.Column("unpaid", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "counts_holidays", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "not_in_probation", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column(
            "paid_on_leaving",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("days_a_year >= 0", name="ck_leave_types_days_a_year"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_leave_types_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_leave_types_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_leave_types_tenant_id_id"),
        schema="mod_people",
    )
    op.create_table(
        "holidays",
        sa.Column("on_day", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_holidays_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_holidays_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "on_day", name="uq_holidays_day"),
        schema="mod_people",
    )
    op.create_table(
        "employment_contracts",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(length=80), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("notice_days", sa.Integer(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "ends_on IS NULL OR ends_on >= starts_on", name="ck_contracts_dates"
        ),
        sa.CheckConstraint(
            "notice_days >= 0", name="ck_employment_contracts_notice_days"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_employment_contracts_employee_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_employment_contracts_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_employment_contracts_tenant_id_id"
        ),
        schema="mod_people",
    )
    op.create_index(
        "ix_employment_contracts_employee_id",
        "employment_contracts",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "employment_periods",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("started_on", sa.Date(), nullable=False),
        sa.Column("ended_on", sa.Date(), nullable=False),
        sa.Column(
            "how",
            sa.Enum(
                "resigned", "terminated", "retired", name="ending", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("ordered_by", sa.Uuid(), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_employment_periods_employee",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_employment_periods_tenant_id_id"
        ),
        schema="mod_people",
    )
    op.create_index(
        "ix_employment_periods_employee",
        "employment_periods",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "employee_private",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("nationality", sa.String(length=2), nullable=True),
        sa.Column("tax_secret_sealed", sa.Text(), nullable=True),
        sa.Column("tax_changed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pension_secret_sealed", sa.Text(), nullable=True),
        sa.Column("pension_changed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("identity_secret_sealed", sa.Text(), nullable=True),
        sa.Column("identity_changed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("medical_secret_sealed", sa.Text(), nullable=True),
        sa.Column("medical_changed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("housing_secret_sealed", sa.Text(), nullable=True),
        sa.Column("housing_changed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_employee_private_employee_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_employee_private_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "employee_id", name="uq_private_employee"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_employee_private_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_employee_private_employee_id",
        "employee_private",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "leave_requests",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("leave_type_id", sa.Uuid(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("until_day", sa.Date(), nullable=False),
        sa.Column("days", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "submitted",
                "approved",
                "refused",
                "cancelled",
                name="leavestatus",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("half_day", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(length=400), nullable=True),
        sa.Column("asked_party_id", sa.Uuid(), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("refusal", sa.String(length=400), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("until_day >= from_day", name="ck_leave_requests_dates"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_leave_requests_employee",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "leave_type_id"],
            ["mod_people.leave_types.tenant_id", "mod_people.leave_types.id"],
            name="fk_leave_requests_leave_type",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_leave_requests_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_leave_requests_asked",
        "leave_requests",
        ["tenant_id", "asked_party_id", "status"],
        unique=False,
        schema="mod_people",
    )
    op.create_index(
        "ix_leave_requests_employee",
        "leave_requests",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "leave_movements",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("leave_type_id", sa.Uuid(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("days", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column(
            "cause",
            sa.Enum(
                "grant",
                "brought",
                "taken",
                "returned",
                "ended",
                "paid",
                "correction",
                name="cause",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("note", sa.String(length=400), nullable=True),
        sa.Column("made_by", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_leave_movements_employee",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "leave_type_id"],
            ["mod_people.leave_types.tenant_id", "mod_people.leave_types.id"],
            name="fk_leave_movements_leave_type",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_leave_movements_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "request_id", "cause", name="uq_leave_movements_once"
        ),
        schema="mod_people",
    )
    op.create_index(
        "ix_leave_movements_employee",
        "leave_movements",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "attendance_days",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("on_day", sa.Date(), nullable=False),
        sa.Column("came_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "present",
                "half_day",
                "absent",
                "holiday",
                "from_home",
                name="attended",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column(
            "noted",
            sa.Enum("self", "hr", "correction", name="notedby", native_enum=False),
            nullable=False,
        ),
        sa.Column("remark", sa.String(length=400), nullable=True),
        sa.Column("came_latitude", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("came_longitude", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("left_latitude", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("left_longitude", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_attendance_days_employee",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "on_day", name="uq_attendance_day"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_attendance_days_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_attendance_days_employee",
        "attendance_days",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "attendance_corrections",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("until_day", sa.Date(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "submitted",
                "approved",
                "refused",
                name="correctionstatus",
                native_enum=False,
            ),
            nullable=False,
        ),
        sa.Column("explanation", sa.String(length=400), nullable=False),
        sa.Column(
            "ask",
            sa.Enum(
                "correction",
                "come_late",
                "leave_early",
                name="attendanceask",
                native_enum=False,
            ),
            server_default="correction",
            nullable=False,
        ),
        sa.Column("asked_party_id", sa.Uuid(), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("until_day >= from_day", name="ck_corrections_dates"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_attendance_corrections_employee",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_attendance_corrections_tenant_id_id"
        ),
        schema="mod_people",
    )
    op.create_index(
        "ix_attendance_corrections_employee",
        "attendance_corrections",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "dependants",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("relation", sa.String(length=60), nullable=False),
        sa.Column("phone", sa.String(length=40), nullable=True),
        sa.Column("born_on", sa.Date(), nullable=True),
        sa.Column(
            "emergency_contact", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_dependants_employee_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_dependants_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_dependants_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_dependants_employee_id",
        "dependants",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "suspensions",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("until_day", sa.Date(), nullable=True),
        sa.Column("with_pay", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("explanation", sa.String(length=400), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_suspensions_employee_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_suspensions_tenant",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "until_day IS NULL OR until_day >= from_day", name="ck_suspensions_dates"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_suspensions_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_suspensions_employee_id",
        "suspensions",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "qualifications",
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("kind_of", sa.String(length=80), nullable=False),
        sa.Column("subject", sa.String(length=160), nullable=False),
        sa.Column("school", sa.String(length=160), nullable=True),
        sa.Column("ends_on", sa.Date(), nullable=True),
        sa.Column("finished_year", sa.Integer(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["mod_people.employees.tenant_id", "mod_people.employees.id"],
            name="fk_qualifications_employee_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_qualifications_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_qualifications_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_qualifications_employee_id",
        "qualifications",
        ["tenant_id", "employee_id"],
        unique=False,
        schema="mod_people",
    )
    op.create_table(
        "required_courses",
        sa.Column("designation_id", sa.Uuid(), nullable=False),
        sa.Column("course_code", sa.String(length=120), nullable=False),
        sa.Column("required_by", sa.Date(), nullable=False),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "designation_id"],
            ["mod_people.designations.tenant_id", "mod_people.designations.id"],
            name="fk_required_courses_designation_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_required_courses_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "designation_id",
            "course_code",
            name="uq_required_courses_title_course",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_required_courses_tenant_id_id"),
        schema="mod_people",
    )
    op.create_index(
        "ix_required_courses_designation_id",
        "required_courses",
        ["tenant_id", "designation_id"],
        unique=False,
        schema="mod_people",
    )
    op.execute("ALTER TABLE mod_people.grades ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.grades FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY grades_tenant_isolation ON mod_people.grades USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.grades TO app_user")
    op.execute("ALTER TABLE mod_people.leave_types ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.leave_types FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY leave_types_tenant_isolation ON mod_people.leave_types USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.leave_types TO app_user"
    )
    op.execute("ALTER TABLE mod_people.holidays ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.holidays FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY holidays_tenant_isolation ON mod_people.holidays USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.holidays TO app_user"
    )
    op.execute("ALTER TABLE mod_people.employment_contracts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.employment_contracts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY employment_contracts_tenant_isolation ON mod_people.employment_contracts USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.employment_contracts TO app_user"
    )
    op.execute("ALTER TABLE mod_people.employment_periods ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.employment_periods FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY employment_periods_tenant_isolation ON mod_people.employment_periods USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.employment_periods TO app_user"
    )
    op.execute("ALTER TABLE mod_people.employee_private ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.employee_private FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY employee_private_tenant_isolation ON mod_people.employee_private USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.employee_private TO app_user"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_tax_secret_sealed BEFORE INSERT OR UPDATE ON mod_people.employee_private FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('tax_secret_sealed')"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_pension_secret_sealed BEFORE INSERT OR UPDATE ON mod_people.employee_private FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('pension_secret_sealed')"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_identity_secret_sealed BEFORE INSERT OR UPDATE ON mod_people.employee_private FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('identity_secret_sealed')"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_housing_secret_sealed BEFORE INSERT OR UPDATE ON mod_people.employee_private FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('housing_secret_sealed')"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_medical_secret_sealed BEFORE INSERT OR UPDATE ON mod_people.employee_private FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('medical_secret_sealed')"
    )
    op.execute("ALTER TABLE mod_people.leave_requests ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.leave_requests FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY leave_requests_tenant_isolation ON mod_people.leave_requests USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.leave_requests TO app_user"
    )
    op.execute("ALTER TABLE mod_people.leave_movements ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.leave_movements FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY leave_movements_tenant_isolation ON mod_people.leave_movements USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT ON mod_people.leave_movements TO app_user")
    op.execute("ALTER TABLE mod_people.attendance_days ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.attendance_days FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY attendance_days_tenant_isolation ON mod_people.attendance_days USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.attendance_days TO app_user"
    )
    op.execute(
        "ALTER TABLE mod_people.attendance_corrections ENABLE ROW LEVEL SECURITY"
    )
    op.execute("ALTER TABLE mod_people.attendance_corrections FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY attendance_corrections_tenant_isolation ON mod_people.attendance_corrections USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.attendance_corrections TO app_user"
    )
    op.execute("ALTER TABLE mod_people.dependants ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.dependants FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY dependants_tenant_isolation ON mod_people.dependants USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.dependants TO app_user"
    )
    op.execute("ALTER TABLE mod_people.suspensions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.suspensions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY suspensions_tenant_isolation ON mod_people.suspensions USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.suspensions TO app_user"
    )
    op.execute("ALTER TABLE mod_people.qualifications ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.qualifications FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY qualifications_tenant_isolation ON mod_people.qualifications USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.qualifications TO app_user"
    )
    op.execute("ALTER TABLE mod_people.required_courses ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_people.required_courses FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY required_courses_tenant_isolation ON mod_people.required_courses USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_people.required_courses TO app_user"
    )
    _staff_columns()


def _staff_columns() -> None:
    """The directory's own table gains a grade and the name kept from Party."""
    op.add_column("employees", sa.Column("grade_id", sa.Uuid()), schema="mod_people")
    op.add_column(
        "employees", sa.Column("employee_name", sa.String(200)), schema="mod_people"
    )
    op.create_foreign_key(
        "fk_employees_grade",
        "employees",
        "grades",
        ["tenant_id", "grade_id"],
        ["tenant_id", "id"],
        source_schema="mod_people",
        referent_schema="mod_people",
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_employees_grade",
        "employees",
        ["tenant_id", "grade_id"],
        schema="mod_people",
    )
    bind = op.get_bind()
    scope = sa.text("SELECT set_config('app.current_tenant', :t, true)")
    for (tenant,) in bind.execute(sa.text("SELECT id FROM public.tenants")).all():
        bind.execute(scope, {"t": str(tenant)})
        bind.execute(
            sa.text(
                "UPDATE mod_people.employees e SET employee_name = "
                "left(p.display_name, 200) FROM public.parties p "
                "WHERE e.tenant_id = :t AND p.tenant_id = e.tenant_id "
                "AND p.id = e.party_id"
            ),
            {"t": tenant},
        )
    bind.execute(scope, {"t": ""})


def downgrade() -> None:
    op.drop_index("ix_employees_grade", "employees", schema="mod_people")
    op.drop_constraint("fk_employees_grade", "employees", schema="mod_people")
    op.drop_column("employees", "employee_name", schema="mod_people")
    op.drop_column("employees", "grade_id", schema="mod_people")
    op.drop_table("required_courses", schema="mod_people")
    op.drop_table("qualifications", schema="mod_people")
    op.drop_table("suspensions", schema="mod_people")
    op.drop_table("dependants", schema="mod_people")
    op.drop_table("attendance_corrections", schema="mod_people")
    op.drop_table("attendance_days", schema="mod_people")
    op.drop_table("leave_movements", schema="mod_people")
    op.drop_table("leave_requests", schema="mod_people")
    op.drop_table("employee_private", schema="mod_people")
    op.drop_table("employment_periods", schema="mod_people")
    op.drop_table("employment_contracts", schema="mod_people")
    op.drop_table("holidays", schema="mod_people")
    op.drop_table("leave_types", schema="mod_people")
    op.drop_table("grades", schema="mod_people")
