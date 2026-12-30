"""Grievances, and who may and may never read each one.

Revision ID: pe_0032_grievances
Revises: pe_0031_return_day
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pe_0032_grievances"
down_revision = "pe_0031_return_day"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)
_SCHEMA = "mod_people"


def _common(table: str) -> tuple[object, ...]:
    return (
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{table}_tenant",
            ondelete="CASCADE",
        ),
    )


def _isolate(table: str, grants: str) -> None:
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT {grants} ON {where} TO app_user")


def _moment(name: str, required: bool = False) -> sa.Column[object]:
    if required:
        return sa.Column(
            name,
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        )
    return sa.Column(name, sa.DateTime(timezone=True))


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "grievances",
        *_common("grievances"),
        _moment("created_at", True),
        _moment("updated_at", True),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("matter", sa.String(120), nullable=False),
        sa.Column("about_words", sa.String(160)),
        sa.Column("happened", sa.String(4000), nullable=False),
        sa.Column("status", sa.String(13), nullable=False),
        sa.Column("decision", sa.String(2000)),
        sa.Column("notes", sa.String(20000)),
        _moment("sent_at"),
        _moment("decided_at"),
        sa.Column("entered_why", sa.String(500)),
        sa.CheckConstraint(
            "status IN ('draft', 'raised', 'being_handled', 'decided', 'closed', "
            "'taken_back', 'removed')",
            name="ck_grievances_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            [f"{_SCHEMA}.employees.tenant_id", f"{_SCHEMA}.employees.id"],
            name="fk_grievances_employee_id",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_grievances_employee_id",
        "grievances",
        ["tenant_id", "employee_id"],
        schema=_SCHEMA,
    )
    _isolate("grievances", "SELECT, INSERT, UPDATE")
    op.create_table(
        "grievance_people",
        *_common("grievance_people"),
        sa.Column("grievance_id", sa.Uuid(), nullable=False),
        sa.Column("employee_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(8), nullable=False),
        sa.Column("why", sa.String(8), nullable=False),
        sa.Column("added_by_party_id", sa.Uuid(), nullable=False),
        _moment("added_at", True),
        sa.UniqueConstraint(
            "tenant_id",
            "grievance_id",
            "employee_id",
            "role",
            name="uq_grievance_people_once",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "grievance_id"],
            [f"{_SCHEMA}.grievances.tenant_id", f"{_SCHEMA}.grievances.id"],
            name="fk_grievance_people_grievance_id",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    # a tick is taken off a draft before it is sent
    _isolate("grievance_people", "SELECT, INSERT, UPDATE, DELETE")


def downgrade() -> None:
    op.drop_table("grievance_people", schema=_SCHEMA)
    op.drop_table("grievances", schema=_SCHEMA)
