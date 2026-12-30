"""Add the recycle bin: what is in it, and each tenant's choices per type.

Revision ID: re_0002_recycle_bin
Revises: re_0001_records
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "re_0002_recycle_bin"
down_revision = "re_0001_records"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "tenant_audit_log.v1")
depends_on = resolve_depends_on(REQUIRES)


def _columns() -> tuple[sa.Column[Any], ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("record_type", sa.String(120), nullable=False),
    )


def _constraints(name: str) -> tuple[sa.Constraint, ...]:
    return (
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "bin_entries",
        *_columns(),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("item_count", sa.Integer(), nullable=False),
        sa.Column("deleted_by", sa.Uuid(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("remove_after", sa.DateTime(timezone=True), nullable=False),
        *_constraints("bin_entries"),
        sa.UniqueConstraint(
            "tenant_id", "record_type", "record_id", name="uq_bin_entries_record"
        ),
        schema="mod_records",
    )
    op.create_index(
        "ix_bin_entries_tenant_id", "bin_entries", ["tenant_id"], schema="mod_records"
    )
    op.create_index(
        "ix_bin_entries_due",
        "bin_entries",
        ["tenant_id", "remove_after"],
        schema="mod_records",
    )
    op.create_table(
        "bin_type_settings",
        *_columns(),
        sa.Column("can_delete", sa.Boolean(), nullable=False),
        sa.Column("days", sa.Integer(), nullable=False),
        *_constraints("bin_type_settings"),
        sa.UniqueConstraint(
            "tenant_id", "record_type", name="uq_bin_type_settings_type"
        ),
        sa.CheckConstraint(
            "days >= 0 AND days <= 3650", name="ck_bin_type_settings_days"
        ),
        schema="mod_records",
    )
    op.create_index(
        "ix_bin_type_settings_tenant_id",
        "bin_type_settings",
        ["tenant_id"],
        schema="mod_records",
    )
    op.create_table(
        "bin_settings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("removal_limit", sa.Integer(), nullable=False),
        *_constraints("bin_settings"),
        sa.UniqueConstraint("tenant_id", name="uq_bin_settings_tenant"),
        sa.CheckConstraint(
            "removal_limit >= 1 AND removal_limit <= 10000",
            name="ck_bin_settings_removal_limit",
        ),
        schema="mod_records",
    )
    op.create_index(
        "ix_bin_settings_tenant_id",
        "bin_settings",
        ["tenant_id"],
        schema="mod_records",
    )
    op.execute("ALTER TABLE mod_records.bin_entries ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_records.bin_entries FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY bin_entries_tenant_isolation ON mod_records.bin_entries USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_records.bin_entries TO app_user;"
    )
    op.execute("ALTER TABLE mod_records.bin_type_settings ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_records.bin_type_settings FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY bin_type_settings_tenant_isolation ON mod_records.bin_type_settings USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_records.bin_type_settings TO app_user;"
    )

    op.execute("ALTER TABLE mod_records.bin_settings ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_records.bin_settings FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY bin_settings_tenant_isolation ON mod_records.bin_settings USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_records.bin_settings TO app_user;"
    )


def downgrade() -> None:
    op.drop_table("bin_settings", schema="mod_records")
    op.drop_table("bin_type_settings", schema="mod_records")
    op.drop_table("bin_entries", schema="mod_records")
