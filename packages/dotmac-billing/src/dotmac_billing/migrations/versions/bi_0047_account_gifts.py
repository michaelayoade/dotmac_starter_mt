"""An account given to a customer keeps what it was before, what the customer
sees of it, and a way back while nothing was added since.

One new table. The function bi_0043 made is replaced: a customer is set only
with an open gift, and taken off only with it and nothing new on the account.
An account given before this has no gift and no way back; its customer sees it
as before.

Revision ID: bi_0047_account_gifts
Revises: bi_0043_account_holder_change
"""

from __future__ import annotations

# ruff: noqa: S608 - closed identifiers; no input reaches this DDL

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "bi_0047_account_gifts"
down_revision = "bi_0043_account_holder_change"
branch_labels = None
depends_on = None

_SCHEMA = "mod_billing"
_TABLE = "account_gifts"
_GIFTS = f"{_SCHEMA}.{_TABLE}"
_GUARD = f"{_SCHEMA}.refuse_another_customer"
_ROW = f"{_SCHEMA}.guard_account_gift"
_FOOTPRINT = f"{_SCHEMA}.account_footprint"
_FIXED = (
    "id",
    "tenant_id",
    "billing_account_id",
    "customer_id",
    "holder_name",
    "holder_address",
    "given_at",
    "given_by",
    "footprint",
)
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


def _footprint() -> str:
    counts = " UNION ALL ".join(
        f"SELECT '{name}'::text AS what, count(*) AS n FROM {_SCHEMA}.{table} "
        f"WHERE tenant_id = tenant AND billing_account_id = account{extra}"
        for name, table, extra in _COUNTED
    )
    # an event names its document, not the account
    counts += (
        " UNION ALL SELECT 'document_events'::text, count(*) "
        f"FROM {_SCHEMA}.document_events e JOIN {_SCHEMA}.documents d "
        "ON d.tenant_id = e.tenant_id AND d.id = e.document_id "
        "WHERE e.tenant_id = tenant AND d.billing_account_id = account"
    )
    return f"""
        CREATE FUNCTION {_FOOTPRINT}(tenant uuid, account uuid) RETURNS jsonb
        LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog AS $$
          SELECT jsonb_object_agg(what, n) FROM (
            SELECT what, sum(n)::bigint AS n FROM ({counts}) counted GROUP BY what
          ) totals
        $$;
        GRANT EXECUTE ON FUNCTION {_FOOTPRINT}(uuid, uuid) TO app_user;
    """  # nosec B608 -- closed identifiers; no input reaches this DDL


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.create_table(
        _TABLE,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("holder_name", sa.String(255)),
        sa.Column("holder_address", sa.String(500)),
        sa.Column(
            "sees_earlier", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "given_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.Column(
            "footprint",
            JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("given_by", sa.Uuid()),
        sa.Column("narrowed_at", sa.DateTime(timezone=True)),
        sa.Column("narrowed_by", sa.Uuid()),
        sa.Column("taken_back_at", sa.DateTime(timezone=True)),
        sa.Column("taken_back_by", sa.Uuid()),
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
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"uq_{_TABLE}_open",
        _TABLE,
        ["tenant_id", "billing_account_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("taken_back_at IS NULL"),
    )
    old = ", ".join(f"OLD.{name}" for name in _FIXED)
    new = ", ".join(f"NEW.{name}" for name in _FIXED)
    op.execute(f"""
        ALTER TABLE {_GIFTS} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_GIFTS} FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON {_GIFTS}
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        REVOKE ALL ON {_GIFTS} FROM PUBLIC, app_user, platform_api;
        GRANT SELECT, INSERT, UPDATE ON {_GIFTS} TO app_user;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL
    op.execute(_footprint())
    op.execute(f"""
        CREATE FUNCTION {_ROW}() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        DECLARE held record;
        BEGIN
          SELECT a.customer_id, a.holder_name, a.holder_address INTO held
            FROM {_SCHEMA}.billing_accounts a
            WHERE a.tenant_id = NEW.tenant_id AND a.id = NEW.billing_account_id
            FOR UPDATE;
          IF TG_OP = 'INSERT' THEN
            IF NOT FOUND OR held.customer_id IS NOT NULL
               OR ROW(NEW.holder_name, NEW.holder_address)
                  IS DISTINCT FROM ROW(held.holder_name, held.holder_address)
               OR NEW.taken_back_at IS NOT NULL THEN
              RAISE EXCEPTION 'a gift says what the account is now'
                USING ERRCODE = '23514';
            END IF;
            NEW.given_at := clock_timestamp();
            NEW.footprint := {_FOOTPRINT}(NEW.tenant_id, NEW.billing_account_id);
            RETURN NEW;
          END IF;
          IF OLD.taken_back_at IS NOT NULL
             OR ROW({new}) IS DISTINCT FROM ROW({old})
             OR (NEW.sees_earlier AND NOT OLD.sees_earlier)
             OR (NEW.taken_back_at IS NOT NULL AND held.customer_id IS NOT NULL)
          THEN
            RAISE EXCEPTION 'a gift only narrows and ends, once'
              USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER {_TABLE}_guard BEFORE INSERT OR UPDATE ON {_GIFTS}
          FOR EACH ROW EXECUTE FUNCTION {_ROW}();
        CREATE OR REPLACE FUNCTION {_GUARD}() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        DECLARE gift record;
        BEGIN
          IF NEW.customer_id IS NOT DISTINCT FROM OLD.customer_id THEN
            RETURN NEW;
          END IF;
          IF OLD.customer_id IS NOT NULL AND NEW.customer_id IS NOT NULL THEN
            RAISE EXCEPTION 'the account keeps its customer'
              USING ERRCODE = '23514';
          END IF;
          SELECT g.holder_name, g.holder_address, g.footprint INTO gift
            FROM {_GIFTS} g
            WHERE g.tenant_id = NEW.tenant_id AND g.billing_account_id = NEW.id
              AND g.customer_id = COALESCE(NEW.customer_id, OLD.customer_id)
              AND g.taken_back_at IS NULL;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'a customer is given or taken off only with a gift'
              USING ERRCODE = '23514';
          END IF;
          IF NEW.customer_id IS NULL AND (
               ROW(NEW.holder_name, NEW.holder_address)
                 IS DISTINCT FROM ROW(gift.holder_name, gift.holder_address)
               OR {_FOOTPRINT}(NEW.tenant_id, NEW.id)
                 IS DISTINCT FROM gift.footprint) THEN
            RAISE EXCEPTION 'something was added since the account was given'
              USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM {_GIFTS})
          THEN RAISE EXCEPTION 'cannot downgrade: accounts were given'; END IF;
        END $$;
        CREATE OR REPLACE FUNCTION {_GUARD}() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
        BEGIN
          IF OLD.customer_id IS NOT NULL
             AND NEW.customer_id IS DISTINCT FROM OLD.customer_id THEN
            RAISE EXCEPTION 'the account keeps its customer'
              USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
    """)  # nosec B608 -- closed identifiers; no input reaches this DDL
    op.drop_table(_TABLE, schema=_SCHEMA)
    op.execute(f"DROP FUNCTION {_ROW}()")
    op.execute(f"DROP FUNCTION {_FOOTPRINT}(uuid, uuid)")
