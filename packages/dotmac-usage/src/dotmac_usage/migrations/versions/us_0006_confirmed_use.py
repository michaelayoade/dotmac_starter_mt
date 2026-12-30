"""Use that is nobody's is kept with its reason, and how far the session reports
have been read is saved. It only adds: no kept row is rewritten.

Revision ID: us_0006_confirmed_use
Revises: us_0005_session_start
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "us_0006_confirmed_use"
down_revision = "us_0005_session_start"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage"
_REPORTS = "usage_session_reports"


def _zero(name: str) -> sa.Column:
    return sa.Column(name, sa.BigInteger(), nullable=False, server_default="0")


def upgrade() -> None:
    for column in (
        sa.Column("withheld", sa.String(16)),
        _zero("held_in"),
        _zero("held_out"),
        sa.Column("holder_customer_id", sa.Uuid()),
    ):
        op.add_column(_REPORTS, column, schema=_SCHEMA)
    for column in (_zero("unclear_bytes"), sa.Column("unclear_why", sa.String(120))):
        op.add_column("usage_days", column, schema=_SCHEMA)
    at = sa.DateTime(timezone=True)
    op.create_table(
        "usage_feed_places",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("read_to", at),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_usage_feed_places_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_places_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", name="uq_usage_places_once"),
        schema=_SCHEMA,
    )
    op.execute(
        """
        ALTER TABLE mod_usage.usage_feed_places ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_usage.usage_feed_places FORCE ROW LEVEL SECURITY;
        CREATE POLICY usage_feed_places_tenant_isolation
          ON mod_usage.usage_feed_places
          USING (tenant_id = public.app_current_tenant_id())
          WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_usage.usage_feed_places TO app_user;
        """
    )


def downgrade() -> None:
    op.drop_table("usage_feed_places", schema=_SCHEMA)
    for name in ("unclear_why", "unclear_bytes"):
        op.drop_column("usage_days", name, schema=_SCHEMA)
    for name in ("holder_customer_id", "held_out", "held_in", "withheld"):
        op.drop_column(_REPORTS, name, schema=_SCHEMA)
