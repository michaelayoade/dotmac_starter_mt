"""Ready answers, replies that wait for their time, files to be fetched.

Revision ID: ib_0005_replies_and_files
Revises: ib_0004_customer_and_channels
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ib_0005_replies_and_files"
down_revision = "ib_0004_customer_and_channels"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_inbox"


def _table(name: str, *columns: Any) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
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
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _table(
        "ready_answers",
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ready_answers_tenant_id_id"),
    )
    _table(
        "later_replies",
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("send_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="waiting"),
        sa.Column("problem", sa.String(120), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            [f"{_SCHEMA}.conversations.tenant_id", f"{_SCHEMA}.conversations.id"],
            name="fk_later_replies_conversation",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_later_replies_tenant_id_id"),
    )
    op.create_index(
        "ix_later_replies_due",
        "later_replies",
        ["tenant_id", "status", "send_at"],
        schema=_SCHEMA,
    )
    _table(
        "message_attachments",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            [f"{_SCHEMA}.messages.tenant_id", f"{_SCHEMA}.messages.id"],
            name="fk_message_attachments_message",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "message_id",
            "position",
            name="uq_message_attachments_position",
        ),
    )
    op.create_index(
        "ix_message_attachments_status",
        "message_attachments",
        ["tenant_id", "status"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in ("message_attachments", "later_replies", "ready_answers"):
        op.drop_table(name, schema=_SCHEMA)
