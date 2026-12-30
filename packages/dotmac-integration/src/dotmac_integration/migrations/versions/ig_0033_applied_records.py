"""The newest version applied of each record another application publishes.

One table under forced row security. It holds ids, numbers and a restore mark
only, so going back drops it: an older version could then be applied again.

Revision ID: ig_0033_applied_records
Revises: ig_0030_scheduled_telling
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0033_applied_records"
down_revision = "ig_0030_scheduled_telling"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_applied_records"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("resource", sa.String(100), nullable=False),
        sa.Column("record_id", sa.String(100), nullable=False),
        sa.Column("mark", sa.String(128), nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "installation_id",
            "resource",
            "record_id",
            name=f"uq_{_TABLE}_one",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY {_TABLE}_tenant_isolation ON {where}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for role in ("PUBLIC", "platform_api", "app_user"):
        op.execute(f"REVOKE ALL ON {where} FROM {role};")
    for role in ("app_user", "app_admin"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role};")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
