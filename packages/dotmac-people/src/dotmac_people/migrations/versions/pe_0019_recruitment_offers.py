"""pe_0019_recruitment_offers: job offers under forced row security, and on an
application the day it is seen until, when its details were destroyed, and the
status "hired".

Revision ID: pe_0019_recruitment_offers
Revises: pe_0018_leave_payouts
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0019_recruitment_offers"
down_revision = "pe_0018_leave_payouts"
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


_BEFORE = "'new', 'shortlisted', 'interview', 'chosen', 'not_taken', 'withdrawn'"


def _statuses(said: str) -> None:
    op.drop_constraint("ck_job_applications_status", "job_applications", schema=_SCHEMA)
    op.create_check_constraint(
        "ck_job_applications_status",
        "job_applications",
        f"status IN ({said})",
        schema=_SCHEMA,
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for name in ("seen_until", "destroyed_on"):
        op.add_column("job_applications", sa.Column(name, sa.Date()), schema=_SCHEMA)
    _statuses(_BEFORE + ", 'hired'")
    op.add_column(
        "job_applications", sa.Column("employee_id", sa.Uuid()), schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_job_applications_employee_id",
        "job_applications",
        "employees",
        ["tenant_id", "employee_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    _create(
        "job_offers",
        _id("application_id"),
        _id("designation_id", False),
        _id("employment_type_id", False),
        _day("starts_on"),
        sa.Column("ends_on", sa.Date()),
        sa.Column("notice_days", sa.Integer()),
        _text("pay", 160, False),
        _text("terms", None, False),
        sa.Column("valid_until", sa.Date()),
        sa.Column("status", sa.String(12), server_default="draft", nullable=False),
        sa.Column("answered_on", sa.Date()),
        _id("employee_id", False),
        _to("job_offers", "application_id", "job_applications"),
        _to("job_offers", "designation_id", "designations"),
        _to("job_offers", "employment_type_id", "employment_types"),
        _to("job_offers", "employee_id", "employees"),
        sa.CheckConstraint(
            "status IN ('draft', 'sent', 'accepted', 'declined', 'withdrawn', "
            "'expired')",
            name="ck_job_offers_status",
        ),
    )
    for name, where in (
        ("live", "status IN ('draft', 'sent', 'accepted')"),
        ("hired", "employee_id IS NOT NULL"),
    ):
        op.create_index(
            f"uq_job_offers_{name}",
            "job_offers",
            ["tenant_id", "application_id"],
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text(where),
        )


def downgrade() -> None:
    op.drop_table("job_offers", schema=_SCHEMA)
    _statuses(_BEFORE)
    for name in ("seen_until", "destroyed_on", "employee_id"):
        op.drop_column("job_applications", name, schema=_SCHEMA)
