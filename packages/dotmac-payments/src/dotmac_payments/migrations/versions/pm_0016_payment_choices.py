"""The invoices a payer chose to pay by one payment.

Revision ID: pm_0016_payment_choices
Revises: pm_0015_not_there

One table under forced row-level security. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pm_0016_payment_choices"
down_revision = "pm_0015_not_there"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payments"


def upgrade() -> None:
    op.create_table(
        "payment_choices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("target_reference", sa.String(160), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payment_choices_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "target_reference",
            "document_id",
            name="uq_payment_choices_document",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_payment_choices_of_document",
        "payment_choices",
        ["tenant_id", "document_id"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_payments.payment_choices ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_payments.payment_choices FORCE ROW LEVEL SECURITY;
        CREATE POLICY payment_choices_tenant_isolation
            ON mod_payments.payment_choices
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_payments.payment_choices TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("payment_choices", schema=_SCHEMA)
