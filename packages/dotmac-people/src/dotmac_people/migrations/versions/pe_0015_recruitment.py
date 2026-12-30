"""pe_0015_recruitment: job openings, who recruits for them, applications,
interviews and each interviewer's note, under forced row security.

Revision ID: pe_0015_recruitment
Revises: pe_0017_link_tries
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0015_recruitment"
down_revision = "pe_0017_link_tries"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_people"


def _id(name: str, needed: bool = True) -> Any:
    return sa.Column(name, sa.Uuid(), nullable=not needed)


def _text(name: str, length: int | None, needed: bool = True) -> Any:
    held = sa.Text() if length is None else sa.String(length)
    return sa.Column(name, held, nullable=not needed)


def _day(name: str) -> Any:
    return sa.Column(name, sa.Date(), nullable=False)


def _moment(name: str) -> Any:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def _to(table: str, column: str, target: str) -> Any:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        name=f"fk_{table}_{column}",
        ondelete="RESTRICT",
    )


def _create(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        *parts,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _create(
        "job_openings",
        _text("title", 160),
        _id("designation_id", False),
        _id("department_id", False),
        _text("place", 160, False),
        _text("body", None, False),
        sa.Column("places", sa.Integer(), server_default="1", nullable=False),
        sa.Column("closes_on", sa.Date()),
        sa.Column("status", sa.String(12), server_default="draft", nullable=False),
        sa.Column("kept_until", sa.Date()),
        _to("job_openings", "designation_id", "designations"),
        _to("job_openings", "department_id", "departments"),
        sa.CheckConstraint(
            "status IN ('draft', 'open', 'on_hold', 'closed', 'filled', 'cancelled')",
            name="ck_job_openings_status",
        ),
    )
    _create(
        "opening_recruiters",
        _id("opening_id"),
        _id("employee_id"),
        _day("created_on"),
        sa.Column("ended_on", sa.Date()),
        _to("opening_recruiters", "opening_id", "job_openings"),
        _to("opening_recruiters", "employee_id", "employees"),
        sa.UniqueConstraint(
            "tenant_id", "opening_id", "employee_id", name="uq_opening_recruiter"
        ),
    )
    _create(
        "job_applications",
        _id("opening_id"),
        _text("name", 160),
        _text("email", 254),
        _text("phone", 40, False),
        _text("letter", None, False),
        _day("agreed_on"),
        sa.Column("agreed_days", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(12), server_default="new", nullable=False),
        _to("job_applications", "opening_id", "job_openings"),
        sa.CheckConstraint(
            "status IN ('new', 'shortlisted', 'interview', 'chosen', "
            "'not_taken', 'withdrawn')",
            name="ck_job_applications_status",
        ),
    )

    _create(
        "job_interviews",
        _id("application_id"),
        _day("on_day"),
        _text("time_of_day", 40, False),
        _text("venue", 160, False),
        sa.Column("status", sa.String(12), server_default="planned", nullable=False),
        _to("job_interviews", "application_id", "job_applications"),
        sa.CheckConstraint(
            "status IN ('planned', 'held', 'cancelled')",
            name="ck_job_interviews_status",
        ),
    )
    _create(
        "job_interviewers",
        _id("interview_id"),
        _id("employee_id"),
        _day("asked_on"),
        _text("note", None, False),
        sa.Column("answer", sa.String(12)),
        _to("job_interviewers", "interview_id", "job_interviews"),
        _to("job_interviewers", "employee_id", "employees"),
        sa.UniqueConstraint(
            "tenant_id", "interview_id", "employee_id", name="uq_job_interviewer"
        ),
    )


def downgrade() -> None:
    for name in (
        "job_interviewers",
        "job_interviews",
        "job_applications",
        "opening_recruiters",
        "job_openings",
    ):
        op.drop_table(name, schema=_SCHEMA)
