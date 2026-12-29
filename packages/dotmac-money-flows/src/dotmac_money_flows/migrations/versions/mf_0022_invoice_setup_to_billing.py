"""What invoices say is billing's: two rights and four settings of an earlier
version move to it, each once. The ways to pay are not copied: mf_0004 was in no
tag and on no remote branch, so no installation holds any; where the old table
holds a row the step stops before it changes anything.

Revision ID: mf_0022_invoice_setup_to_billing
Revises: mf_0021_asked_after_restore
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.renamed_rights import carry_rights, carry_settings
from dotmac_kernel.migrations.row_security import require_every_organisation

from alembic import op

revision = "mf_0022_invoice_setup_to_billing"
down_revision = "mf_0021_asked_after_restore"
branch_labels = None
depends_on = None

RENAMES = {
    "money_flows.invoice_setup.read": "billing.invoice_setup.read",
    "money_flows.invoice_setup.change": "billing.invoice_setup.change",
    "money_flows.invoice_setup.export": "billing.invoice_setup.export",
    "money_flows.invoice_setup.import": "billing.invoice_setup.import",
}
_KEYS = (
    "invoice_series",
    "invoice_fact_kind",
    "invoice_tax_basis",
    "company_charges_vat",
)


def upgrade() -> None:
    require_every_organisation("mf_0022")
    held = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM mod_mflows.invoice_payment_choices")
    )
    if held:
        raise RuntimeError(
            f"cannot upgrade to mf_0022: {held} ways to pay are recorded here. "
            "Note them, remove them, and type them again in Billing's invoice "
            "setup after the upgrade. Nothing was changed."
        )
    op.drop_table("invoice_payment_choices", schema="mod_mflows")
    carry_rights(RENAMES)
    carry_settings(_KEYS, old="money_flows", new="billing")


def downgrade() -> None:
    require_every_organisation("mf_0022")
    op.create_table(
        "invoice_payment_choices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("account_code", sa.String(60), nullable=True),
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
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_invoice_payment_choices_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id", "currency_code", name="uq_invoice_payment_choices_currency"
        ),
        schema="mod_mflows",
    )
    op.execute(
        """
        ALTER TABLE mod_mflows.invoice_payment_choices ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_mflows.invoice_payment_choices FORCE ROW LEVEL SECURITY;
        CREATE POLICY invoice_payment_choices_tenant_isolation
            ON mod_mflows.invoice_payment_choices
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_mflows.invoice_payment_choices
            TO app_user;
        """
    )
    carry_rights(RENAMES, back=True)
    carry_settings(_KEYS, old="billing", new="money_flows")
