"""Payees: whom money is paid to or comes from.

Drafted from the record's definition (payees).

Revision ID: bk_0003_payees
Revises: bk_0002_weight_floor
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "bk_0003_payees"
down_revision = "bk_0002_weight_floor"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
)
depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    op.create_table(
        "payees",
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "payee_type",
            sa.Enum(
                "vendor",
                "customer",
                "employee",
                "bank",
                "tax",
                "utility",
                "other",
                name="payeetype",
                native_enum=False,
            ),
            server_default="other",
            nullable=False,
        ),
        sa.Column("name_patterns", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("match_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_matched_at", sa.DateTime(timezone=True), nullable=True),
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
            "payee_type IN ('vendor', 'customer', 'employee', 'bank', 'tax', 'utility', 'other')",
            name="ck_payees_payee_type",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_payees_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payees_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_payees_name"),
        schema="mod_banking",
    )
    op.execute("ALTER TABLE mod_banking.payees ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_banking.payees FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY payees_tenant_isolation ON mod_banking.payees USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON mod_banking.payees TO app_user")


def downgrade() -> None:
    op.drop_table("payees", schema="mod_banking")
