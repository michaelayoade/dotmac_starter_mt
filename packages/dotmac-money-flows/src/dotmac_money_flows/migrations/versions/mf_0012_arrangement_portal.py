"""Arrangements a customer asks for, and what they see of agreed ones.

Revision ID: mf_0012_arrangement_portal
Revises: mf_0011_service_stop_marks

Two new tables. No row changes. Where the customer catalogue is bound, both
are keyed to the customer they belong to.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.prerequisites import is_bound, resolve_depends_on

from alembic import op

revision = "mf_0012_arrangement_portal"
down_revision = "mf_0011_service_stop_marks"
branch_labels = None
_CUSTOMERS = "customer_catalog.v1"
# Optional: ordered after the customer catalogue only where one is bound.
_HAS_CUSTOMERS = is_bound(_CUSTOMERS)
depends_on = resolve_depends_on((_CUSTOMERS,) if _HAS_CUSTOMERS else ())

_SCHEMA = "mod_mflows"


def _table(name: str, *columns: sa.Column) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_id"),
        schema=_SCHEMA,
    )
    op.execute(
        f"""
        ALTER TABLE {_SCHEMA}.{name} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {_SCHEMA}.{name} FORCE ROW LEVEL SECURITY;
        CREATE POLICY {name}_tenant_isolation ON {_SCHEMA}.{name}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON {_SCHEMA}.{name} TO app_user;
        """
    )


def upgrade() -> None:
    _table(
        "arrangement_asks",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("billing_account_id", sa.Uuid(), nullable=True),
        sa.Column("number_of_parts", sa.Integer(), nullable=False),
        sa.Column("first_day", sa.Date(), nullable=False),
        sa.Column("asked_said", sa.String(1000), nullable=False),
        sa.Column("status", sa.String(9), nullable=False),
        sa.Column("reason", sa.String(200), nullable=True),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "uq_arrangement_asks_open",
        "arrangement_asks",
        ["tenant_id", "billing_account_id"],
        unique=True,
        postgresql_where=sa.text("status = 'asked'"),
        schema=_SCHEMA,
    )
    _table(
        "customer_arrangements",
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("parts_said", sa.String(1000), nullable=False),
        sa.Column("standing", sa.String(120), nullable=False),
        sa.Column("agreed_at", sa.DateTime(timezone=True), nullable=False),
    )

    if not _HAS_CUSTOMERS:
        return
    for name in ("arrangement_asks", "customer_arrangements"):
        op.create_foreign_key(
            f"fk_{name}_customer",
            name,
            "customer_accounts",
            ["tenant_id", "customer_id"],
            ["tenant_id", "id"],
            source_schema=_SCHEMA,
            referent_schema="mod_customers",
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    for name in ("customer_arrangements", "arrangement_asks"):
        op.drop_table(name, schema=_SCHEMA)
