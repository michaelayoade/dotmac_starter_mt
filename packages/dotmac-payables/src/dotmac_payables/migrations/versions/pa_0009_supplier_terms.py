"""What holds for one supplier: days to pay and usual accounts.

Revision ID: pa_0009_supplier_terms
Revises: pa_0008_bills_advances
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "pa_0009_supplier_terms"
down_revision = "pa_0008_bills_advances"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "party_person_catalog.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_payables"


def _record(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        *parts,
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
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        schema=_S,
    )
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def _supplier(table: str) -> None:
    op.create_foreign_key(
        f"fk_{table}_supplier",
        table,
        "parties",
        ["tenant_id", "supplier"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema="public",
        ondelete="RESTRICT",
    )
    op.create_index(f"ix_{table}_supplier", table, ["tenant_id", "supplier"], schema=_S)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _record(
        "supplier_terms",
        sa.Column("supplier", sa.Uuid(), nullable=False),
        sa.Column("payment_days", sa.Integer(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=True),
        sa.Column("tax_code", sa.Uuid(), nullable=True),
        sa.Column("tax_code_name", sa.String(200), nullable=True),
        sa.Column("expense_account", sa.Uuid(), nullable=True),
        sa.Column("expense_account_name", sa.String(200), nullable=True),
        sa.Column("liability_account", sa.Uuid(), nullable=True),
        sa.Column("liability_account_name", sa.String(200), nullable=True),
        sa.Column("tax_account", sa.Uuid(), nullable=True),
        sa.Column("tax_account_name", sa.String(200), nullable=True),
        sa.CheckConstraint("payment_days >= 0", name="ck_supplier_terms_days"),
        sa.UniqueConstraint("tenant_id", "supplier", name="uq_supplier_terms_supplier"),
    )
    _supplier("supplier_terms")
    for column in (
        sa.Column("project_id", sa.Uuid(), nullable=True),
        sa.Column("project_name", sa.String(200), nullable=True),
        sa.Column("vehicle_id", sa.Uuid(), nullable=True),
        sa.Column("vehicle_name", sa.String(200), nullable=True),
    ):
        op.add_column("supplier_bill_lines", column, schema=_S)


def downgrade() -> None:
    op.drop_column("supplier_bill_lines", "vehicle_name", schema=_S)
    op.drop_column("supplier_bill_lines", "vehicle_id", schema=_S)
    op.drop_column("supplier_bill_lines", "project_name", schema=_S)
    op.drop_column("supplier_bill_lines", "project_id", schema=_S)
    op.drop_table("supplier_terms", schema=_S)
