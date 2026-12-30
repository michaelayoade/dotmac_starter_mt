"""Session reports, use by day, corrections and counters.

``us_0001`` keeps its bytes. The downgrade refuses while anything was counted.

Revision ID: us_0002_days_and_counters
Revises: us_0001_usage_facts
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "us_0002_days_and_counters"
down_revision = "us_0001_usage_facts"
branch_labels = None
depends_on = resolve_depends_on(("customer_catalog.v1",))

_SCHEMA = "mod_usage"
_TABLES = (
    "usage_session_reports",
    "usage_days",
    "usage_day_corrections",
    "usage_meters",
)


def _common() -> list[Any]:
    at = sa.DateTime(timezone=True)
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
    ]


def _tenant(table: str) -> list[Any]:
    return [
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
    ]


def _customer(table: str) -> None:
    op.create_foreign_key(
        f"fk_{table}_customer",
        table,
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )


def upgrade() -> None:
    at = sa.DateTime(timezone=True)
    big = sa.BigInteger()
    op.create_table(
        "usage_session_reports",
        *_common(),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("session_ref", sa.String(200), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("reported_at", at, nullable=False),
        sa.Column("in_total", big, nullable=False),
        sa.Column("out_total", big, nullable=False),
        sa.Column("used_in", big, nullable=False),
        sa.Column("used_out", big, nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        *_tenant("usage_session_reports"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_reports_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "source",
            "session_ref",
            "reported_at",
            name="uq_usage_reports_once",
        ),
        sa.CheckConstraint(
            "in_total >= 0 AND out_total >= 0 AND used_in >= 0 AND used_out >= 0",
            name="ck_usage_reports_not_negative",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_usage_reports_day",
        "usage_session_reports",
        ["tenant_id", "service_id", "day"],
        schema=_SCHEMA,
    )
    op.create_table(
        "usage_days",
        *_common(),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("in_bytes", big, nullable=False),
        sa.Column("out_bytes", big, nullable=False),
        sa.Column("correction_bytes", big, nullable=False),
        sa.Column("total_bytes", big, nullable=False),
        *_tenant("usage_days"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_days_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "service_id", "day", name="uq_usage_days_once"
        ),
        sa.CheckConstraint("total_bytes >= 0", name="ck_usage_days_not_negative"),
        schema=_SCHEMA,
    )
    _customer("usage_days")
    op.create_table(
        "usage_day_corrections",
        *_common(),
        sa.Column("day_id", sa.Uuid(), nullable=False),
        sa.Column("delta_bytes", big, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("corrected_by", sa.String(160), nullable=False),
        sa.Column("corrected_at", at, nullable=False),
        *_tenant("usage_day_corrections"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "day_id"],
            [f"{_SCHEMA}.usage_days.tenant_id", f"{_SCHEMA}.usage_days.id"],
            ondelete="CASCADE",
            name="fk_usage_day_fixes_day",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_day_fixes_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_table(
        "usage_meters",
        *_common(),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("last_report_at", at, nullable=True),
        sa.Column("not_known_since", at, nullable=True),
        *_tenant("usage_meters"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_meters_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "service_id", name="uq_usage_meters_service"),
        schema=_SCHEMA,
    )
    _customer("usage_meters")
    for table in _TABLES:
        name = f"{_SCHEMA}.{table}"
        op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {name} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        rights = "SELECT, INSERT"
        if table != "usage_day_corrections":
            rights += ", UPDATE"
        op.execute(f"GRANT {rights} ON {name} TO app_user;")


def downgrade() -> None:
    op.execute("LOCK TABLE mod_usage.usage_session_reports IN ACCESS EXCLUSIVE MODE;")
    used = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT (SELECT count(*) FROM mod_usage.usage_session_reports)"
                " + (SELECT count(*) FROM mod_usage.usage_days)"
            )
        )
        .scalar_one()
    )
    if used:
        raise RuntimeError(f"{used} usage record(s) would be lost")
    for table in reversed(_TABLES):
        op.drop_table(table, schema=_SCHEMA)
