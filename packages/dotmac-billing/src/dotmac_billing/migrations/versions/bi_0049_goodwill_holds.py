"""Goodwill kept for a charge that was paid and has no invoice yet (tenant plane).

One new table, as ``bi_0034`` made for money, and counted as something on an
account given to a customer (``bi_0047``).

Revision ID: bi_0049_goodwill_holds
Revises: bi_0048_draft_withdrawn
Create Date: 2026-12-27
"""

from __future__ import annotations

# ruff: noqa: S608 - closed identifiers; no input reaches this DDL
import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "bi_0049_goodwill_holds"
down_revision = "bi_0048_draft_withdrawn"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = "goodwill_holds"
_NAME = ("source_system", "source_kind", "source_fact_id", "source_fact_version")
_FOOTPRINT = f"{_SCHEMA}.account_footprint"
#: What counts as something on an account: name, table, extra condition.
_COUNTED = (
    ("documents", "documents", " AND lifecycle <> 'draft'"),
    ("drafts", "invoice_drafts", ""),
    ("payments", "confirmed_settlements", ""),
    ("bookings", "posting_groups", ""),
    ("charges", "rated_obligations", ""),
    ("withheld_tax", "withholding_discharges", ""),
    ("withheld_tax", "withholding_releases", ""),
    ("held_money", "funding_holds", ""),
    ("held_money", "funding_holds", " AND ended_at IS NOT NULL"),
    ("held_money", "settlement_earmarks", ""),
    ("held_money", "settlement_earmark_effects", ""),
    ("credits", "non_cash_credit_grants", ""),
    ("credits", "non_cash_credit_effects", ""),
    ("terms", "billing_account_terms_versions", ""),
    ("paid_days", "paid_time_changes", ""),
    ("paid_days", "credit_waits", ""),
    ("paid_days", "paid_time_waits", ""),
    ("bounced", "bounced_money", ""),
)
_WITH_GOODWILL_HOLDS = (
    *_COUNTED,
    ("held_money", _TABLE, ""),
    ("held_money", _TABLE, " AND ended_at IS NOT NULL"),
)


def _footprint(counted: tuple[tuple[str, str, str], ...]) -> str:
    """``account_footprint`` of ``bi_0047``, replaced: the same, over ``counted``."""
    counts = " UNION ALL ".join(
        f"SELECT '{name}'::text AS what, count(*) AS n FROM {_SCHEMA}.{table} "
        f"WHERE tenant_id = tenant AND billing_account_id = account{extra}"
        for name, table, extra in counted
    )
    # an event names its document, not the account
    counts += (
        " UNION ALL SELECT 'document_events'::text, count(*) "
        f"FROM {_SCHEMA}.document_events e JOIN {_SCHEMA}.documents d "
        "ON d.tenant_id = e.tenant_id AND d.id = e.document_id "
        "WHERE e.tenant_id = tenant AND d.billing_account_id = account"
    )
    return f"""
        CREATE OR REPLACE FUNCTION {_FOOTPRINT}(tenant uuid, account uuid)
        RETURNS jsonb
        LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog AS $$
          SELECT jsonb_object_agg(what, n) FROM (
            SELECT what, sum(n)::bigint AS n FROM ({counts}) counted GROUP BY what
          ) totals
        $$;
    """  # nosec B608 -- closed identifiers; no input reaches this DDL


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
    fixed = (
        "id",
        "tenant_id",
        "billing_account_id",
        "currency",
        "minor_units",
        "amount",
        *_NAME,
        "held_from",
        "created_at",
    )
    old = ", ".join(f"OLD.{name}" for name in fixed)
    new = ", ".join(f"NEW.{name}" for name in fixed)
    op.execute(f"""
        ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_SCHEMA}.{_TABLE}
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON {_SCHEMA}.{_TABLE} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{_TABLE} TO app_user;
        CREATE FUNCTION {_SCHEMA}.guard_goodwill_hold()
        RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.ended_at IS NOT NULL
               OR ROW({new}) IS DISTINCT FROM ROW({old}) THEN
                RAISE EXCEPTION 'a goodwill hold only ends, and only once'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER {_TABLE}_guard BEFORE UPDATE ON {_SCHEMA}.{_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_SCHEMA}.guard_goodwill_hold();
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL
    op.execute(_footprint(_WITH_GOODWILL_HOLDS))


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM {_SCHEMA}.{_TABLE})
          THEN RAISE EXCEPTION 'cannot downgrade: goodwill was kept'; END IF;
        END $$;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL
    op.execute(_footprint(_COUNTED))
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.execute(f"DROP FUNCTION {_SCHEMA}.guard_goodwill_hold()")
