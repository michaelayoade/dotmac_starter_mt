"""Which file of a filed return replaces which, and why.

Revision ID: tx_0009_return_evidence
Revises: tx_0008_payments
Create Date: 2026-12-27

One new table, written once; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "tx_0009_return_evidence"
down_revision = "tx_0008_payments"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tax"


def upgrade() -> None:
    op.create_table(
        "tax_return_file_replacements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("return_id", sa.Uuid(), nullable=False),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("by_file_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("replaced_by_id", sa.Uuid(), nullable=False),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "return_id"],
            ["mod_tax.tax_returns.tenant_id", "mod_tax.tax_returns.id"],
            ondelete="RESTRICT",
            name="fk_tax_return_file_replacements_return",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_tax_return_file_replacements_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "return_id",
            "file_id",
            name="uq_tax_return_file_replacements_file",
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_tax.tax_return_file_replacements ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_tax.tax_return_file_replacements FORCE ROW LEVEL SECURITY;
        CREATE POLICY tax_return_file_replacements_tenant_isolation ON mod_tax.tax_return_file_replacements USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_tax.tax_return_file_replacements TO app_user;
        """
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM mod_tax.tax_return_file_replacements)")
    ):
        raise RuntimeError("cannot downgrade tx_0009: replacements are recorded")
    op.drop_table("tax_return_file_replacements", schema=_SCHEMA)
