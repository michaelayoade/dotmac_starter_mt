"""pe_0014_competencies: job descriptions and who has read them, competencies, what a
job title asks and who has them, under forced row security.

Revision ID: pe_0014_competencies
Revises: pe_0013_work_places
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0014_competencies"
down_revision = "pe_0013_work_places"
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
        "job_descriptions",
        _id("designation_id"),
        _text("edition", 40),
        _text("body", None),
        sa.Column("status", sa.String(12), server_default="draft", nullable=False),
        _to("job_descriptions", "designation_id", "designations"),
        sa.UniqueConstraint(
            "tenant_id", "designation_id", "edition", name="uq_job_description_edition"
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'replaced')",
            name="ck_job_descriptions_status",
        ),
    )
    _create(
        "job_description_reads",
        _id("description_id"),
        _id("employee_id"),
        _moment("read_at"),
        _to("job_description_reads", "description_id", "job_descriptions"),
        _to("job_description_reads", "employee_id", "employees"),
        sa.UniqueConstraint(
            "tenant_id",
            "description_id",
            "employee_id",
            name="uq_job_description_read",
        ),
    )
    _create(
        "competencies",
        _text("name", 160),
        _text("description", 1000, False),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_competencies_name"),
    )
    _create(
        "role_competencies",
        _id("designation_id"),
        _id("competency_id"),
        sa.Column("ended_on", sa.Date()),
        _to("role_competencies", "designation_id", "designations"),
        _to("role_competencies", "competency_id", "competencies"),
        sa.UniqueConstraint(
            "tenant_id",
            "designation_id",
            "competency_id",
            name="uq_role_competency",
        ),
    )
    _create(
        "person_competencies",
        _id("employee_id"),
        _id("competency_id"),
        _text("proof", 400),
        sa.Column("ends_on", sa.Date()),
        sa.Column("ended_on", sa.Date()),
        _to("person_competencies", "employee_id", "employees"),
        _to("person_competencies", "competency_id", "competencies"),
    )


def downgrade() -> None:
    for name in (
        "person_competencies",
        "role_competencies",
        "competencies",
        "job_description_reads",
        "job_descriptions",
    ):
        op.drop_table(name, schema=_SCHEMA)
