"""What a provider paid out, and the payments in it.

Revision ID: pm_0008_provider_payouts
Revises: pm_0007_refund_outcomes

Two append-only tables under forced row-level security.
"""

from __future__ import annotations

# Closed Payments-owned schema/table identifiers only.
import sqlalchemy as sa

from alembic import op

revision = "pm_0008_provider_payouts"
down_revision = "pm_0007_refund_outcomes"
branch_labels = None
depends_on = None
_SCHEMA = "mod_payments"
_TABLES = ("provider_payouts", "provider_payout_lines")
_MONEY = sa.Numeric(20, 6)


def upgrade() -> None:
    op.create_table(
        "provider_payouts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("payout_reference", sa.String(160), nullable=False),
        sa.Column("currency_code", sa.String(3), nullable=False),
        sa.Column("net_amount", _MONEY, nullable=False),
        sa.Column("paid_on", sa.Date(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("withdrawn_by", sa.Uuid(), nullable=True),
        sa.Column("withdrawn_why", sa.String(400), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_provider_payouts_tenant_id"),
        sa.CheckConstraint("net_amount > 0", name="ck_provider_payouts_net"),
        schema=_SCHEMA,
    )
    op.create_table(
        "provider_payout_lines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("payout_id", sa.Uuid(), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("external_reference", sa.String(160), nullable=False),
        sa.Column("gross_amount", _MONEY, nullable=False),
        sa.Column("withdrawn", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payout_id"],
            [
                "mod_payments.provider_payouts.tenant_id",
                "mod_payments.provider_payouts.id",
            ],
            ondelete="RESTRICT",
            name="fk_payout_lines_payout",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payout_lines_tenant_id"),
        sa.CheckConstraint("gross_amount > 0", name="ck_payout_lines_money"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_provider_payouts_reference",
        "provider_payouts",
        ["tenant_id", "provider_type", "payout_reference"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("withdrawn_at IS NULL"),
    )
    op.create_index(
        "uq_payout_lines_payment",
        "provider_payout_lines",
        ["tenant_id", "provider_type", "external_reference"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("NOT withdrawn"),
    )
    op.execute("""
        CREATE FUNCTION mod_payments.refuse_payout_mutation() RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
            -- the one change: marked as taken back, once, and nothing else
            IF TG_OP = 'UPDATE' AND TG_TABLE_NAME = 'provider_payouts' THEN
                IF OLD.withdrawn_at IS NULL AND NEW.withdrawn_at IS NOT NULL
                   AND to_jsonb(NEW) - 'withdrawn_at' - 'withdrawn_by'
                       - 'withdrawn_why' = to_jsonb(OLD) - 'withdrawn_at'
                       - 'withdrawn_by' - 'withdrawn_why' THEN
                    RETURN NULL;
                END IF;
            ELSIF TG_OP = 'UPDATE' THEN
                IF NOT OLD.withdrawn AND NEW.withdrawn
                   AND to_jsonb(NEW) - 'withdrawn' = to_jsonb(OLD) - 'withdrawn' THEN
                    RETURN NULL;
                END IF;
            END IF;
            RAISE EXCEPTION 'provider payouts are append-only'
                USING ERRCODE = 'restrict_violation';
        END $$
    """)
    for table in _TABLES:
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {_SCHEMA}.{table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {_SCHEMA}.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id())"
        )
        op.execute(f"GRANT SELECT, INSERT ON {_SCHEMA}.{table} TO app_user")
        marks = (
            "withdrawn_at, withdrawn_by, withdrawn_why"
            if table == "provider_payouts"
            else "withdrawn"
        )
        op.execute(f"GRANT UPDATE ({marks}) ON {_SCHEMA}.{table} TO app_user")
        op.execute(
            f"CREATE TRIGGER {table}_immutable AFTER UPDATE OR DELETE "
            f"ON {_SCHEMA}.{table} FOR EACH ROW "
            "EXECUTE FUNCTION mod_payments.refuse_payout_mutation()"
        )


def downgrade() -> None:
    op.drop_table("provider_payout_lines", schema=_SCHEMA)
    op.drop_table("provider_payouts", schema=_SCHEMA)
    op.execute("DROP FUNCTION mod_payments.refuse_payout_mutation()")
