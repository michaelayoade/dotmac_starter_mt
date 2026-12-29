"""Payments that never came in, and what they were taken off.

Revision ID: bi_0037_bounced_money
Revises: bi_0036_invoice_drafts
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0037_bounced_money"
down_revision = "bi_0036_invoice_drafts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = "bounced_money"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.add_column(
        "confirmed_settlements",
        sa.Column("why_after_bounce", sa.Text()),
        schema=_SCHEMA,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid()),
        sa.Column("credit_note_id", sa.Uuid()),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_account",
        _TABLE,
        ["tenant_id", "billing_account_id"],
        schema=_SCHEMA,
    )
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{_TABLE}
          USING (tenant_id = current_setting('app.current_tenant', true)::uuid)
          WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);
        REVOKE ALL ON {_SCHEMA}.{_TABLE} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT ON {_SCHEMA}.{_TABLE} TO app_user;
        CREATE TRIGGER {_TABLE}_append_only BEFORE UPDATE OR DELETE
          ON {_SCHEMA}.{_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.refuse_mutation();
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.drop_column("confirmed_settlements", "why_after_bounce", schema=_SCHEMA)
