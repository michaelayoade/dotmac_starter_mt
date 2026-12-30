"""Who may claim from a queue.

Revision ID: io_0006_queue_members
Revises: io_0005_severity_is_text
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "io_0006_queue_members"
down_revision = "io_0005_severity_is_text"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox_ops"
_TABLE = "inbox_queue_members"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("public.tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("queue_id", sa.Uuid(), nullable=False),
        sa.Column("member_kind", sa.String(10), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("member_name", sa.String(160), nullable=False),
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
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_inbox_queue_members_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "queue_id",
            "member_kind",
            "member_id",
            name="uq_inbox_queue_members_tenant_queue_member",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "queue_id"],
            [f"{_SCHEMA}.inbox_queues.tenant_id", f"{_SCHEMA}.inbox_queues.id"],
            ondelete="CASCADE",
            name="fk_inbox_queue_members_tenant_queue",
        ),
        sa.CheckConstraint(
            "member_kind IN ('person', 'role', 'department', 'team')",
            name="inbox_member_kind",
        ),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{_TABLE} TO app_user;"
    )


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
