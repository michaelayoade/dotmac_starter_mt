"""Money held for a charge that was paid and has no invoice yet (tenant plane).

Revision ID: bi_0034_funding_holds
Revises: bi_0033_payment_payer

One new table. Nothing existing changes. A hold's account, amount and name never
change, at most one stands per name, and it ends once, saying how.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0034_funding_holds"
down_revision = "bi_0033_payment_payer"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_TABLE = "funding_holds"
_NAME = ("source_system", "source_kind", "source_fact_id", "source_fact_version")


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("why", sa.String(16), nullable=False),
        sa.Column("source_system", sa.String(120), nullable=False),
        sa.Column("source_kind", sa.String(120), nullable=False),
        sa.Column("source_fact_id", sa.String(255), nullable=False),
        sa.Column("source_fact_version", sa.String(120), nullable=False),
        sa.Column("held_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_how", sa.String(8), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "billing_account_id"],
            [
                f"{_SCHEMA}.billing_accounts.tenant_id",
                f"{_SCHEMA}.billing_accounts.id",
            ],
            name=f"fk_{_TABLE}_account",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.CheckConstraint("amount > 0", name=f"ck_{_TABLE}_amount"),
        sa.CheckConstraint("why IN ('charge', 'pay_back')", name=f"ck_{_TABLE}_why"),
        sa.CheckConstraint(
            "(ended_at IS NULL AND ended_how IS NULL AND document_id IS NULL) OR "
            "(ended_at IS NOT NULL AND ended_how = 'let_go' AND document_id IS NULL) "
            "OR (ended_at IS NOT NULL AND ended_how = 'used' "
            "AND document_id IS NOT NULL)",
            name=f"ck_{_TABLE}_ended",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        f"uq_{_TABLE}_standing",
        _TABLE,
        ["tenant_id", *_NAME],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        f"ix_{_TABLE}_account",
        _TABLE,
        ["tenant_id", "billing_account_id"],
        schema=_SCHEMA,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    fixed = ", ".join(
        (
            "id",
            "tenant_id",
            "billing_account_id",
            "currency",
            "minor_units",
            "amount",
            "why",
            *_NAME,
            "held_from",
            "created_at",
        )
    )
    old = fixed.replace(", ", ", OLD.")
    new = fixed.replace(", ", ", NEW.")
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{_TABLE}
          USING (tenant_id = current_setting('app.current_tenant', true)::uuid)
          WITH CHECK (tenant_id = current_setting('app.current_tenant', true)::uuid);
        REVOKE ALL ON {_SCHEMA}.{_TABLE} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{_TABLE} TO app_user;
        CREATE FUNCTION {_SCHEMA}.guard_funding_hold()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.ended_at IS NOT NULL
               OR ROW(NEW.{new}) IS DISTINCT FROM ROW(OLD.{old}) THEN
                RAISE EXCEPTION 'a funding hold only ends, and only once'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER {_TABLE}_guard BEFORE UPDATE ON {_SCHEMA}.{_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.guard_funding_hold();
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_table(_TABLE, schema=_SCHEMA)
        op.execute(f"DROP FUNCTION {_SCHEMA}.guard_funding_hold()")
