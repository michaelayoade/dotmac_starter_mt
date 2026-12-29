"""Asks to pay, and what a provider ask keeps.

Revision ID: pm_0010_payment_asks
Revises: pm_0009_provider_reports

One table under forced row-level security, and four columns on the intent: the
connection that started it, live or test, and when it was asked about.
"""

from __future__ import annotations

# Closed Payments-owned schema/table identifiers only.
# ruff: noqa: S608
import sqlalchemy as sa

from alembic import op

revision = "pm_0010_payment_asks"
down_revision = "pm_0009_provider_reports"
branch_labels = None
depends_on = None
_SCHEMA = "mod_payments"
_TABLE = "payment_asks"


def upgrade() -> None:
    for column in (
        sa.Column("connection_id", sa.Uuid(), nullable=True),
        sa.Column("live", sa.Boolean(), nullable=True),
        sa.Column("last_asked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_state", sa.String(16), nullable=True),
    ):
        op.add_column("payment_intents", column, schema=_SCHEMA)
    op.create_table(
        "payment_asks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(120), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("payer_contact", sa.String(254), nullable=False),
        sa.Column("delivery_id", sa.Uuid(), nullable=False),
        sa.Column("checkout_url", sa.Text(), nullable=True),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payment_asks_tenant_id"),
        sa.UniqueConstraint("tenant_id", "reference", name="uq_payment_asks_reference"),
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
    op.execute(f"GRANT UPDATE (checkout_url) ON {_SCHEMA}.{_TABLE} TO app_user")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
    for column in (
        "provider_state",
        "answered_at",
        "last_asked_at",
        "live",
        "connection_id",
    ):
        op.drop_column("payment_intents", column, schema=_SCHEMA)
