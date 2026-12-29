"""What is waiting for money, as it is shown.

Revision ID: mf_0005_money_waiting
Revises: mf_0004_invoice_setup
Create Date: 2026-12-26

One new table of words and figures beside the waiting charges, and a trigger:
a charge that stops waiting takes its row with it. No row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "mf_0005_money_waiting"
down_revision = "mf_0004_invoice_setup"
branch_labels = None
depends_on = None

_SCHEMA = "mod_mflows"


def upgrade() -> None:
    op.create_table(
        "money_waiting",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("charge_ref", sa.String(1024), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("description", sa.String(255), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=True),
        sa.Column("to_day", sa.Date(), nullable=True),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="waiting"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_money_waiting_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "charge_ref", name="uq_money_waiting_charge"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_money_waiting_account",
        "money_waiting",
        ["tenant_id", "billing_account_id"],
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_mflows.money_waiting ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_mflows.money_waiting FORCE ROW LEVEL SECURITY;
        CREATE POLICY money_waiting_tenant_isolation ON mod_mflows.money_waiting
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE, DELETE ON mod_mflows.money_waiting TO app_user;
        """
    )
    op.execute(
        """
        CREATE FUNCTION mod_mflows.money_waiting_leaves() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM mod_mflows.money_waiting
             WHERE tenant_id = NEW.tenant_id AND charge_ref = NEW.charge_ref;
            RETURN NEW;
        END $$;
        CREATE TRIGGER funded_charge_instances_leaves_waiting
          AFTER UPDATE ON mod_mflows.funded_charge_instances
          FOR EACH ROW WHEN (NEW.state <> 'pending')
          EXECUTE FUNCTION mod_mflows.money_waiting_leaves();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER funded_charge_instances_leaves_waiting
          ON mod_mflows.funded_charge_instances;
        DROP FUNCTION mod_mflows.money_waiting_leaves();
        """
    )
    # words and figures only, made again by the money run
    op.drop_table("money_waiting", schema=_SCHEMA)
