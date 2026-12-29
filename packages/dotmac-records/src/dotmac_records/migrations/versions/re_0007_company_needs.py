"""The needs an organisation adds to the modules' own.

Revision ID: re_0007_company_needs
Revises: re_0006_mentions
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "re_0007_company_needs"
down_revision = "re_0006_mentions"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_records"
_NAME = "company_needs"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        _NAME,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("record_type", sa.String(120), nullable=False),
        sa.Column("names", sa.String(300), nullable=False),
        sa.Column("at_step", sa.String(60), nullable=False),
        sa.Column("when_field", sa.String(60), nullable=False),
        sa.Column("when_test", sa.String(12), nullable=False),
        sa.Column("when_value", sa.String(200), nullable=False),
        sa.Column("least", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_NAME}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_NAME}_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(f"ix_{_NAME}_tenant_id", _NAME, ["tenant_id"], schema=_SCHEMA)
    table = f"{_SCHEMA}.{_NAME}"
    own = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_NAME}_tenant_isolation ON {table} "
        f"USING ({own}) WITH CHECK ({own});"
    )
    # switched off, never removed
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO app_user;")


def downgrade() -> None:
    op.drop_table(_NAME, schema=_SCHEMA)
