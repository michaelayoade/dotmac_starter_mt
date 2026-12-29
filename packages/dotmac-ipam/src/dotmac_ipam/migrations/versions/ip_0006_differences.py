"""What the last look found wrong in the address records.

One new table; going back drops it.

Revision ID: ip_0006_differences
Revises: ip_0005_held_until
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ip_0006_differences"
down_revision = "ip_0005_held_until"
branch_labels = None
depends_on = None

_SCHEMA = "mod_ipam"
_TABLE = "ip_differences"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_ip_difference_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ip_difference_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "kind", "ref", name="uq_ip_difference_what"),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("ref", sa.String(120), nullable=False),
        sa.Column("detail", sa.String(200), nullable=False),
        sa.Column("repair", sa.String(200), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=False),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
