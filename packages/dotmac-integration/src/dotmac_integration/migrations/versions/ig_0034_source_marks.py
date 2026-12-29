"""The restore mark of each application that sends change lists here.

One table under forced row security, and the sending application beside each
applied version. It holds application names, marks and moments only, so going
back drops it: a restored publisher could then be read unnoticed by a new
connection.

Revision ID: ig_0034_source_marks
Revises: ig_0033_applied_records
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0034_source_marks"
down_revision = "ig_0033_applied_records"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_source_marks"
_APPLIED = "tenant_applied_records"


def upgrade() -> None:
    op.add_column(
        _APPLIED,
        sa.Column(
            "source_application", sa.String(120), nullable=False, server_default=""
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("application", sa.String(120), nullable=False),
        sa.Column("mark", sa.String(128)),
        sa.Column("left_mark", sa.String(128)),
        sa.Column("mark_since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True)),
        sa.Column("seen_mark", sa.String(128), nullable=False, server_default=""),
        sa.Column("seen_connection", sa.Uuid()),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("confirmed_by", sa.Uuid()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_id"),
        sa.UniqueConstraint("tenant_id", "application", name=f"uq_{_TABLE}_one"),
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
    op.drop_column(_APPLIED, "source_application", schema=_SCHEMA)
