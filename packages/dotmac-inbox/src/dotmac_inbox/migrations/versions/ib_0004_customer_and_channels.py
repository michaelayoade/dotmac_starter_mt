"""Who a conversation is with, how it is sorted, and the channels."""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ib_0004_customer_and_channels"
down_revision = "ib_0003_transport_refs"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_inbox"


def _moment(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    # No key to the customers' table: inbox works without that module.
    op.add_column(
        "conversations",
        sa.Column("priority", sa.String(16), nullable=False, server_default="normal"),
        schema=_SCHEMA,
    )
    op.add_column(
        "conversations",
        sa.Column("muted", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    op.add_column(
        "conversations",
        sa.Column("continued_from_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.add_column(
        "conversations",
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_conversations_tenant_customer",
        "conversations",
        ["tenant_id", "customer_id"],
        schema=_SCHEMA,
    )
    op.create_table(
        "channels",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("sort", sa.String(40), nullable=False),
        sa.Column("address", sa.String(160), nullable=False),
        sa.Column("reply_window_hours", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_channels_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_channels_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "sort", "address", name="uq_channels_tenant_sort_address"
        ),
        sa.CheckConstraint(
            "reply_window_hours IS NULL OR reply_window_hours >= 1",
            name="ck_channels_reply_window_hours",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.channels"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY channels_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def downgrade() -> None:
    held = op.get_bind().execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM mod_inbox.channels) OR EXISTS "
            "(SELECT 1 FROM mod_inbox.conversations WHERE customer_id IS NOT NULL)"
        )
    )
    if held.scalar_one():
        raise RuntimeError("cannot downgrade: channels or customer links exist")
    op.drop_table("channels", schema=_SCHEMA)
    op.drop_index(
        "ix_conversations_tenant_customer",
        table_name="conversations",
        schema=_SCHEMA,
    )
    for name in ("customer_id", "continued_from_id", "muted", "priority"):
        op.drop_column("conversations", name, schema=_SCHEMA)
