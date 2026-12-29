"""Which taxes a category carries, from a date.

Revision ID: tx_0007_category_codes
Revises: tx_0006_withheld_from_us
Create Date: 2026-12-26

One new table, rows added and never changed. No row changes elsewhere.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0007_category_codes"
down_revision = "tx_0006_withheld_from_us"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"


def upgrade() -> None:
    op.create_table(
        "tax_category_codes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("category", sa.String(80), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("tax_code_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "tax_code_id"],
            ["mod_tax.tax_codes.tenant_id", "mod_tax.tax_codes.id"],
            ondelete="RESTRICT",
            name="fk_tax_category_codes_code",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_tax_category_codes_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "category",
            "starts_on",
            "tax_code_id",
            name="uq_tax_category_codes_row",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_tax.tax_category_codes ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.tax_category_codes FORCE ROW LEVEL SECURITY;
        CREATE POLICY tax_category_codes_tenant_isolation
            ON mod_tax.tax_category_codes
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_tax.tax_category_codes TO app_user;
        """
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM mod_tax.tax_category_codes)")
    ):
        raise RuntimeError("cannot downgrade tx_0007: its records exist")
    op.drop_table("tax_category_codes", schema=_SCHEMA)
