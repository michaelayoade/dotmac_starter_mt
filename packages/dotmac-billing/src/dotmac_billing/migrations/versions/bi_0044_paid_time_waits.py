"""Paid days that wait for whoever knows the use date (tenant plane).

Revision ID: bi_0044_paid_time_waits
Revises: bi_0040_account_closing

One new table. Nothing existing changes. A wait never changes but ends, once.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0044_paid_time_waits"
down_revision = "bi_0040_account_closing"
branch_labels = None
depends_on = None
_SCHEMA = "mod_billing"
_TABLE = "paid_time_waits"
_FIXED = (
    "id",
    "tenant_id",
    "billing_account_id",
    "document_id",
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
        sa.Column("source_ref", sa.String(255), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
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
        CREATE FUNCTION {_SCHEMA}.guard_paid_time_wait()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.ended_at IS NOT NULL
               OR ROW({new}) IS DISTINCT FROM ROW({old}) THEN
                RAISE EXCEPTION 'a waiting paid time only ends, and only once'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER {_TABLE}_guard BEFORE UPDATE ON {_SCHEMA}.{_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.guard_paid_time_wait();
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def downgrade() -> None:
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_table(_TABLE, schema=_SCHEMA)
        op.execute(f"DROP FUNCTION {_SCHEMA}.guard_paid_time_wait()")
