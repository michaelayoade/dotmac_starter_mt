"""Billing's record of each step of paying credit back (tenant plane).

Revision ID: bi_0035_pay_back
Revises: bi_0034_funding_holds

One new, append-only table. Nothing existing changes.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0035_pay_back"
down_revision = "bi_0034_funding_holds"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_TABLE = "pay_back_postings"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("posting_group_id", sa.Uuid(), nullable=False),
        sa.Column("what", sa.String(8), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("request_ref", sa.String(255), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=False),
        sa.Column("cash_ref", sa.String(240), nullable=True),
        sa.Column("asked_group_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "posting_group_id"],
            [f"{_SCHEMA}.posting_groups.tenant_id", f"{_SCHEMA}.posting_groups.id"],
            name=f"fk_{_TABLE}_group",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.UniqueConstraint("tenant_id", "posting_group_id", name=f"uq_{_TABLE}_group"),
        sa.CheckConstraint("amount > 0", name=f"ck_{_TABLE}_amount"),
        sa.CheckConstraint(
            "(what = 'asked' AND cash_ref IS NULL AND asked_group_id IS NULL) OR "
            "(what = 'paid' AND cash_ref IS NOT NULL AND asked_group_id IS NOT NULL)",
            name=f"ck_{_TABLE}_step",
        ),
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
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_table(_TABLE, schema=_SCHEMA)
