"""A billing account's customer, and paid periods a refund shortened (tenant plane).

One append-only table, empty: a refund of prepaid money writes, in the same
save, until when the invoice is still paid and what of the used time nothing
pays. Money-flows reads it and asks for the used days. The online role has
SELECT and INSERT only.

``billing_accounts.customer_id`` is added empty. Where the customer catalogue is
bound it gets its key, and an account whose ``external_account_ref`` is the id of
a customer of this app gets that customer. No other row or value changes; the
accounts left empty are counted and said.
"""

from __future__ import annotations

import logging

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import is_bound, resolve_depends_on

from alembic import op

revision = "bi_0025_paid_time"
down_revision = "bi_0024_prepaid_closed"
branch_labels = None
_CUSTOMERS = "customer_catalog.v1"
# Optional: ordered after the customer catalogue only where one is bound.
_HAS_CUSTOMERS = is_bound(_CUSTOMERS)
depends_on = resolve_depends_on((_CUSTOMERS,) if _HAS_CUSTOMERS else ())
_SCHEMA = "mod_billing"
_TABLE = "paid_time_changes"
_log = logging.getLogger("alembic.runtime.migration")


def _add_customer() -> None:
    op.add_column(
        "billing_accounts",
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_billing_accounts_customer",
        "billing_accounts",
        ["tenant_id", "customer_id"],
        schema=_SCHEMA,
    )
    if not _HAS_CUSTOMERS:
        return
    op.create_foreign_key(
        "fk_billing_accounts_customer",
        "billing_accounts",
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
        ondelete="RESTRICT",
    )
    bind = op.get_bind()
    left = 0
    # One organisation at a time: row security is forced on both tables.
    for tenant in bind.execute(sa.text("SELECT id FROM public.tenants")).scalars():
        bind.execute(
            sa.text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(tenant)},
        )
        bind.execute(
            sa.text(
                "UPDATE mod_billing.billing_accounts a SET customer_id = c.id "
                "FROM mod_customers.customer_accounts c "
                "WHERE a.tenant_id = :t AND c.tenant_id = :t "
                "AND a.external_account_ref = c.id::text"
            ),
            {"t": tenant},
        )
        left += bind.execute(
            sa.text(
                "SELECT count(*) FROM mod_billing.billing_accounts "
                "WHERE tenant_id = :t AND customer_id IS NULL"
            ),
            {"t": tenant},
        ).scalar_one()
    bind.execute(sa.text("SELECT set_config('app.current_tenant', '', true)"))
    _log.info("%s billing account(s) have no customer of this app", left)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    _add_customer()
    instant = sa.DateTime(timezone=True)
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("source_ref", sa.String(255), nullable=False),
        sa.Column("period_start", instant, nullable=False),
        sa.Column("period_end", instant, nullable=False),
        sa.Column("paid_until", instant, nullable=False),
        sa.Column("used_unpaid", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("minor_units", sa.Integer(), nullable=False),
        sa.Column("recorded_at", instant, nullable=False),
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
            "tenant_id",
            "document_id",
            "period_start",
            "period_end",
            "source_ref",
            name=f"uq_{_TABLE}_source",
        ),
        sa.CheckConstraint("used_unpaid >= 0", name=f"ck_{_TABLE}_used"),
        sa.CheckConstraint(
            "period_start <= paid_until AND period_start < period_end",
            name=f"ck_{_TABLE}_period",
        ),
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
    if ModulePlane.TENANT in selected_module_planes("billing"):
        op.drop_table(_TABLE, schema=_SCHEMA)
        # Dropping the column drops its index and key.
        op.drop_column("billing_accounts", "customer_id", schema=_SCHEMA)
