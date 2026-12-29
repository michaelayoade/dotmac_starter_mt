"""Allowances and top-ups of extra use.

``ur_0001`` keeps its bytes. The downgrade refuses while either exists.

Revision ID: ur_0002_allowances
Revises: ur_0001_usage_rating
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ur_0002_allowances"
down_revision = "ur_0001_usage_rating"
branch_labels = None
depends_on = resolve_depends_on(("customer_catalog.v1",))

_SCHEMA = "mod_usage_rate"
_TABLES = ("usage_allowances", "usage_top_ups", "usage_credits", "plan_allowances")


def _common(table: str) -> list[Any]:
    at = sa.DateTime(timezone=True)
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name=f"fk_{table}_customer",
        ),
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
    ]


def upgrade() -> None:
    op.create_table(
        "usage_allowances",
        *_common("usage_allowances"),
        sa.Column("included_bytes", sa.BigInteger(), nullable=False),
        sa.Column("most_extra_bytes", sa.BigInteger(), nullable=True),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="active"),
        sa.CheckConstraint("state IN ('active')", name="ck_usage_allowances_state"),
        sa.Column("origin", sa.String(16), nullable=False, server_default="plan"),
        sa.Column("reason", sa.String(255), nullable=True),
        sa.CheckConstraint(
            "origin IN ('plan', 'service')", name="ck_usage_allowances_origin"
        ),
        sa.Column("price_per_gigabyte", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "service_id", "effective_from", name="uq_usage_allowances_from"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{_SCHEMA}.rating_rules.tenant_id", f"{_SCHEMA}.rating_rules.id"],
            name="fk_usage_allowances_rule",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "usage_top_ups",
        *_common("usage_top_ups"),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("source_ref", sa.String(160), nullable=False),
        sa.UniqueConstraint("tenant_id", "source_ref", name="uq_usage_top_ups_once"),
        sa.Column("state", sa.String(16), nullable=False, server_default="ordered"),
        sa.Column("price", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("ordered_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "state IN ('ordered', 'usable')", name="ck_usage_top_ups_state"
        ),
        sa.CheckConstraint("bytes > 0", name="ck_usage_top_ups_amount"),
        schema=_SCHEMA,
    )
    op.create_table(
        "usage_credits",
        *_common("usage_credits"),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("obligation_id", sa.Uuid(), nullable=False),
        sa.Column("gigabytes", sa.Numeric(24, 6), nullable=False),
        sa.Column("price", sa.Numeric(20, 6), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="waiting"),
        sa.Column("raised_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refused_reason", sa.String(255), nullable=True),
        sa.Column("decided_by", sa.String(160), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "obligation_id"],
            [
                f"{_SCHEMA}.rated_usage_obligations.tenant_id",
                f"{_SCHEMA}.rated_usage_obligations.id",
            ],
            name="fk_usage_credits_obligation",
        ),
        sa.CheckConstraint(
            "state IN ('waiting', 'approved', 'credited', 'not_charged', "
            "'withdrawn', 'refused', 'to_look_at')",
            name="ck_usage_credits_state",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "plan_allowances",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("plan_code", sa.String(80), nullable=False),
        sa.Column("included_bytes", sa.BigInteger(), nullable=False),
        sa.Column("most_extra_bytes", sa.BigInteger(), nullable=True),
        sa.Column("price_code", sa.String(80), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_plan_allowances_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_plan_allowances_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "plan_id", "effective_from", name="uq_plan_allowances_from"
        ),
        schema=_SCHEMA,
    )
    # a price has one code and many from-days
    op.drop_constraint("uq_rating_rules_tenant_code", "rating_rules", schema=_SCHEMA)
    op.create_unique_constraint(
        "uq_rating_rules_code_from",
        "rating_rules",
        ["tenant_id", "code", "effective_from"],
        schema=_SCHEMA,
    )
    for table in _TABLES:
        name = f"{_SCHEMA}.{table}"
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {name} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE ON {name} TO app_user;")


def downgrade() -> None:
    used = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT (SELECT count(*) FROM mod_usage_rate.usage_allowances)"
                " + (SELECT count(*) FROM mod_usage_rate.usage_top_ups)"
                " + (SELECT count(*) FROM mod_usage_rate.usage_credits)"
                " + (SELECT count(*) FROM mod_usage_rate.plan_allowances)"
            )
        )
        .scalar_one()
    )
    if used:
        raise RuntimeError(f"{used} usage record(s) would be lost")
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
    op.drop_constraint("uq_rating_rules_code_from", "rating_rules", schema=_SCHEMA)
    op.create_unique_constraint(
        "uq_rating_rules_tenant_code",
        "rating_rules",
        ["tenant_id", "code"],
        schema=_SCHEMA,
    )
