"""Notices: the administrator's rule per notice type, people's opt-outs, and
one row per raised message.

Content, delivery status and receipts are the kernel's dispatch tables; a queued
message records only the dispatch id. Creating a dispatch writes an outbox event,
so `outbox_relay.v1` is verified here.

All three tables are tenant-scoped with ENABLE and FORCE row level security.
The downgrade drops them.

Revision ID: ts_0006_notices
Revises: ts_0005_layout_slug
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ts_0006_notices"
down_revision = "ts_0005_layout_slug"
branch_labels = None
REQUIRES = ("outbox_relay.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_tstudio"


def _json() -> sa.types.TypeEngine:
    return sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _common() -> tuple[sa.Column, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"],
        ["public.tenants.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_tenant",
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "notice_rules",
        *_common(),
        sa.Column("notice_code", sa.String(80), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("channels", _json(), nullable=False),
        sa.Column("audiences", _json(), nullable=False),
        sa.Column("roles", _json(), nullable=False),
        sa.Column("quiet_start", sa.String(5), nullable=True),
        sa.Column("quiet_end", sa.String(5), nullable=True),
        sa.Column("may_opt_out", sa.Boolean(), nullable=False),
        _tenant_fk("notice_rules"),
        sa.UniqueConstraint("tenant_id", "notice_code", name="uq_notice_rules_code"),
        schema=_SCHEMA,
    )
    op.create_table(
        "notice_opt_outs",
        *_common(),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("notice_code", sa.String(80), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        _tenant_fk("notice_opt_outs"),
        sa.UniqueConstraint(
            "tenant_id",
            "party_id",
            "notice_code",
            "channel",
            name="uq_notice_opt_outs_choice",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "notice_messages",
        *_common(),
        sa.Column("notice_code", sa.String(80), nullable=False),
        sa.Column("dedupe_key", sa.String(200), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(100), nullable=True),
        sa.Column("dispatch_id", sa.Uuid(), nullable=True),
        _tenant_fk("notice_messages"),
        sa.UniqueConstraint(
            "tenant_id",
            "notice_code",
            "dedupe_key",
            "party_id",
            "channel",
            name="uq_notice_messages_once",
        ),
        schema=_SCHEMA,
    )

    # Literal SQL per table: the composed gate reads this file statically.
    op.execute("ALTER TABLE mod_tstudio.notice_rules ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tstudio.notice_rules FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY notice_rules_tenant_isolation ON mod_tstudio.notice_rules
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tstudio.notice_rules TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tstudio.notice_rules "
        "TO platform_api;"
    )
    op.execute("ALTER TABLE mod_tstudio.notice_opt_outs ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tstudio.notice_opt_outs FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY notice_opt_outs_tenant_isolation ON mod_tstudio.notice_opt_outs
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tstudio.notice_opt_outs "
        "TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tstudio.notice_opt_outs "
        "TO platform_api;"
    )
    op.execute("ALTER TABLE mod_tstudio.notice_messages ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tstudio.notice_messages FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY notice_messages_tenant_isolation ON mod_tstudio.notice_messages
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tstudio.notice_messages "
        "TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_tstudio.notice_messages "
        "TO platform_api;"
    )


def downgrade() -> None:
    op.drop_table("notice_messages", schema=_SCHEMA)
    op.drop_table("notice_opt_outs", schema=_SCHEMA)
    op.drop_table("notice_rules", schema=_SCHEMA)
