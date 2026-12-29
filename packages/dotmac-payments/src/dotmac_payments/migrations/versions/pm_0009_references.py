"""A provider's reference to pay one thing by.

Revision ID: pm_0009_references
Revises: pm_0010_payment_asks
Create Date: 2026-12-26

One new table; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0009_references"
down_revision = "pm_0010_payment_asks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"


def upgrade() -> None:
    op.create_table(
        "payment_references",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("subject_kind", sa.String(80), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("order_id", sa.String(100), nullable=False),
        sa.Column("delivery_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(64), nullable=True),
        sa.Column("check_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=True),
        sa.Column("paid_reason", sa.String(500), nullable=True),
        sa.Column("asked_by_id", sa.Uuid(), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_payment_references_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "order_id", name="uq_payment_references_order"
        ),
        sa.CheckConstraint("amount > 0", name="ck_payment_references_amount"),
        sa.CheckConstraint(
            "status IN ('waiting','paid','cancelled','failed')",
            name="ck_payment_references_status",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_payment_references_subject",
        "payment_references",
        ["tenant_id", "subject_kind", "subject_id"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_payments.payment_references ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_payments.payment_references FORCE ROW LEVEL SECURITY;
        CREATE POLICY payment_references_tenant_isolation ON mod_payments.payment_references USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_payments.payment_references TO app_user;
        """
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM mod_payments.payment_references)")
    ):
        raise RuntimeError("cannot downgrade pm_0009: references are recorded")
    op.drop_table("payment_references", schema=_SCHEMA)
