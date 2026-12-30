"""pe_0021_recruitment_page: questions and the public page on an opening,
answers and the words agreed on an application, and a job's role unique only
while it stands.

Revision ID: pe_0021_recruitment_page
Revises: pe_0020_job_roles
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0021_recruitment_page"
down_revision = "pe_0020_job_roles"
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
    op.add_column("job_openings", sa.Column("questions", sa.Text()), schema=_SCHEMA)
    op.add_column(
        "job_openings",
        sa.Column("public", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column("job_openings", sa.Column("not_kept", sa.Integer()), schema=_SCHEMA)
    op.create_check_constraint(
        "ck_job_openings_not_kept", "job_openings", "not_kept >= 0", schema=_SCHEMA
    )
    for name in ("answers", "agreed_words"):
        op.add_column("job_applications", sa.Column(name, sa.Text()), schema=_SCHEMA)
    op.drop_constraint("uq_job_role", "job_roles", schema=_SCHEMA, type_="unique")
    op.create_index(
        "uq_job_role",
        "job_roles",
        ["tenant_id", "designation_id", "role"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("ended_on IS NULL"),
    )
    op.create_check_constraint(
        "ck_job_offers_ends",
        "job_offers",
        "ends_on IS NULL OR ends_on >= starts_on",
        schema=_SCHEMA,
    )
    _create(
        "role_confirmations",
        _id("employee_id"),
        _text("role", 80),
        _id("confirmed_by"),
        sa.Column("confirmed_on", sa.Date(), nullable=False),
        sa.Column("given_on", sa.Date()),
        sa.Column("withdrawn_on", sa.Date()),
        sa.Column("not_given", sa.String(200)),
        _to("role_confirmations", "employee_id", "employees"),
    )


def downgrade() -> None:
    op.drop_table("role_confirmations", schema=_SCHEMA)
    op.drop_constraint("ck_job_offers_ends", "job_offers", schema=_SCHEMA)
    op.drop_index("uq_job_role", "job_roles", schema=_SCHEMA)
    op.create_unique_constraint(
        "uq_job_role",
        "job_roles",
        ["tenant_id", "designation_id", "role"],
        schema=_SCHEMA,
    )
    for name in ("answers", "agreed_words"):
        op.drop_column("job_applications", name, schema=_SCHEMA)
    op.drop_constraint("ck_job_openings_not_kept", "job_openings", schema=_SCHEMA)
    for name in ("questions", "public", "not_kept"):
        op.drop_column("job_openings", name, schema=_SCHEMA)
