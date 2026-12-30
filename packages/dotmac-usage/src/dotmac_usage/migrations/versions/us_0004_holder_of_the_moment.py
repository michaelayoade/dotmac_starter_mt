"""Each report keeps who held the login then and at the session's start, and
whether the session had said stop. Rows from before say neither: their use
stays where it was counted. The day counts the sessions that ended with no
stop.

Revision ID: us_0004_holder_of_the_moment
Revises: us_0003_one_record
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "us_0004_holder_of_the_moment"
down_revision = "us_0003_one_record"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage"
_TABLE = "usage_session_reports"


def upgrade() -> None:
    for name in ("holder_service_id", "began_service_id"):
        op.add_column(_TABLE, sa.Column(name, sa.Uuid()), schema=_SCHEMA)
    op.add_column(
        _TABLE,
        sa.Column("ended", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )

    op.add_column(
        _TABLE,
        sa.Column("no_stop", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column(
        "usage_days",
        sa.Column("unread_stretches", sa.Integer(), nullable=False, server_default="0"),
        schema=_SCHEMA,
    )

    at = sa.DateTime(timezone=True)
    op.create_table(
        "usage_accepted_months",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("unread_days", sa.String(500), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("accepted_by", sa.String(160), nullable=False),
        sa.Column("accepted_at", at, nullable=False),
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_accepted_customer",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_accepted_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "service_id", "period_start", name="uq_usage_accepted_once"
        ),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_usage.usage_accepted_months ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_usage.usage_accepted_months FORCE ROW LEVEL SECURITY;
        CREATE POLICY usage_accepted_months_tenant_isolation
          ON mod_usage.usage_accepted_months
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT ON mod_usage.usage_accepted_months TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("usage_accepted_months", schema=_SCHEMA)
    op.drop_column("usage_days", "unread_stretches", schema=_SCHEMA)
    op.drop_column(_TABLE, "no_stop", schema=_SCHEMA)
    for name in ("ended", "began_service_id", "holder_service_id"):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
