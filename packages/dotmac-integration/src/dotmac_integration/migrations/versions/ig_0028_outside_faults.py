"""What went wrong outside, counted for each connection.

One table under forced row security. It holds reason codes and counts only, so
going back drops it.

Revision ID: ig_0028_outside_faults
Revises: ig_0027_brought_content
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0028_outside_faults"
down_revision = "ig_0027_brought_content"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_outside_faults"


def upgrade() -> None:
    moment = sa.DateTime(timezone=True)
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("connection", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("capability_id", sa.String(160), nullable=False),
        sa.Column("code", sa.String(120), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column("times", sa.Integer(), nullable=False),
        sa.Column("recent", sa.Integer(), nullable=False),
        sa.Column("recent_since", moment, nullable=False),
        sa.Column("first_at", moment, nullable=False),
        sa.Column("last_at", moment, nullable=False),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("retry_id", sa.Uuid(), nullable=True),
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
            "kind",
            "capability_id",
            "code",
            name=f"uq_{_TABLE}_one",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_last", _TABLE, ["tenant_id", "last_at"], schema=_SCHEMA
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
