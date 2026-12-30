"""Credit notes that wait for the tax register (tenant plane).

Revision ID: bi_0038_credit_waits
Revises: bi_0037_bounced_money

One new table. Nothing existing changes. A wait's invoice, amount and reason
never change, and it ends once.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0038_credit_waits"
down_revision = "bi_0037_bounced_money"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_TABLE = "credit_waits"
_FIXED = (
    "id",
    "tenant_id",
    "billing_account_id",
    "document_id",
    "amount",
    "currency",
    "minor_units",
    "reason",
    "source_ref",
    "recorded_at",
)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("held_because", sa.String(300), nullable=False),
        sa.Column("source_ref", sa.String(255), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("credit_note_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "billing_account_id"],
            [
                f"{_SCHEMA}.documents.tenant_id",
                f"{_SCHEMA}.documents.id",
                f"{_SCHEMA}.documents.billing_account_id",
            ],
            name=f"fk_{_TABLE}_document",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.UniqueConstraint(
            "tenant_id", "document_id", "source_ref", name=f"uq_{_TABLE}_source"
        ),
        sa.CheckConstraint("amount > 0", name=f"ck_{_TABLE}_amount"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_account",
        _TABLE,
        ["tenant_id", "billing_account_id"],
        schema=_SCHEMA,
    )
    old = ", ".join(f"OLD.{name}" for name in _FIXED)
    new = ", ".join(f"NEW.{name}" for name in _FIXED)
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{_TABLE}
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON {_SCHEMA}.{_TABLE} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{_TABLE} TO app_user;
        CREATE FUNCTION {_SCHEMA}.guard_credit_wait()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.ended_at IS NOT NULL
               OR ROW({new}) IS DISTINCT FROM ROW({old}) THEN
                RAISE EXCEPTION 'a waiting credit note only ends, and only once'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER {_TABLE}_guard BEFORE UPDATE ON {_SCHEMA}.{_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.guard_credit_wait();
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_table(_TABLE, schema=_SCHEMA)
        op.execute(f"DROP FUNCTION {_SCHEMA}.guard_credit_wait()")
