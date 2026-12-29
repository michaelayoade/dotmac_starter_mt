"""Record a file's declared use, taken-over files and holds.

Additive: two nullable columns and one hold table per installed plane. Files
stored before this revision have no use, so clean-up never touches them. The
online roles may place a hold and release it, never rewrite or delete it.

Revision ID: fi_0005_uses_holds_takeover
Revises: fi_0004_uploader
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fi_0005_uses_holds_takeover"
down_revision = "fi_0004_uploader"
branch_labels = None

MODULE_CODE = "files"
_SCHEMA = "mod_files"
TENANT_REQUIRES = ("tenant_settings.v1",)

depends_on = resolve_depends_on((), module=MODULE_CODE, tenant=TENANT_REQUIRES)


def _stored_tables() -> tuple[str, ...]:
    if ModulePlane.PLATFORM in selected_module_planes(MODULE_CODE):
        return ("stored_files", "platform_stored_files")
    return ("stored_files",)


def _hold_columns() -> list[sa.Column[Any]]:
    stamp = sa.DateTime(timezone=True)
    return [
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("placed_by", sa.Uuid(), nullable=False),
        sa.Column("placed_at", stamp, nullable=False),
        sa.Column("released_by", sa.Uuid(), nullable=True),
        sa.Column("released_at", stamp, nullable=True),
        sa.Column("created_at", stamp, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", stamp, server_default=sa.func.now(), nullable=False),
    ]


def _grant_release(table: str, role: str) -> None:
    op.execute(
        f"GRANT UPDATE (released_at, released_by, updated_at) "
        f"ON mod_files.{table} TO {role};"
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    for table in _stored_tables():
        op.add_column(table, sa.Column("use_code", sa.String(128)), schema=_SCHEMA)
        op.add_column(
            table,
            sa.Column("taken_over_at", sa.DateTime(timezone=True)),
            schema=_SCHEMA,
        )

    op.create_table(
        "file_holds",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *_hold_columns(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_file_holds_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["mod_files.stored_files.tenant_id", "mod_files.stored_files.id"],
            name="fk_file_holds_file",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_file_holds_file", "file_holds", ["tenant_id", "file_id"], schema=_SCHEMA
    )
    op.execute("ALTER TABLE mod_files.file_holds ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_files.file_holds FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY file_holds_tenant_isolation
            ON mod_files.file_holds
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT ON mod_files.file_holds TO {role};")
        _grant_release("file_holds", role)

    if ModulePlane.PLATFORM not in selected_module_planes(MODULE_CODE):
        return
    op.create_table(
        "platform_file_holds",
        sa.Column("id", sa.Uuid(), primary_key=True),
        *_hold_columns(),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["mod_files.platform_stored_files.id"],
            name="fk_platform_file_holds_file",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_platform_file_holds_file",
        "platform_file_holds",
        ["file_id"],
        schema=_SCHEMA,
    )
    for role in ("platform_api", "app_admin"):
        op.execute(f"GRANT SELECT, INSERT ON mod_files.platform_file_holds TO {role};")
        _grant_release("platform_file_holds", role)
    op.execute("REVOKE ALL ON mod_files.platform_file_holds FROM app_user;")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mod_files.platform_file_holds;")
    op.execute("DROP TABLE IF EXISTS mod_files.file_holds;")
    for table in _stored_tables():
        op.drop_column(table, "taken_over_at", schema=_SCHEMA)
        op.drop_column(table, "use_code", schema=_SCHEMA)
