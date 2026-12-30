"""What a provider said that a person has to look at.

Revision ID: pm_0009_provider_reports
Revises: pm_0008_provider_payouts

One table under forced row-level security. What was said cannot be changed;
only the closing columns can.
"""

from __future__ import annotations

# Closed Payments-owned schema/table identifiers only.
# ruff: noqa: S608
import sqlalchemy as sa

from alembic import op

revision = "pm_0009_provider_reports"
down_revision = "pm_0008_provider_payouts"
branch_labels = None
depends_on = None
_SCHEMA = "mod_payments"
_TABLE = "provider_reports"


def upgrade() -> None:
    op.create_table(
        "provider_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("said_key", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("external_reference", sa.String(160), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_by", sa.String(160), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("outcome", sa.String(30), nullable=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=True),
        sa.Column("other_reference", sa.String(160), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_provider_reports_tenant_id"),
        sa.UniqueConstraint("tenant_id", "said_key", name="uq_provider_reports_said"),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_SCHEMA}.{_TABLE} TO app_user")
    op.execute(
        "GRANT UPDATE (closed_at, closed_by, note, outcome, billing_account_id, "
        "other_reference) "
        f"ON {_SCHEMA}.{_TABLE} TO app_user"
    )


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
