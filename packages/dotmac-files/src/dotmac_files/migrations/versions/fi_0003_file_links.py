"""Add the link between a record and the stored file it uses.

One table per declared plane, additive to the released revisions. A file has at
most one unreleased link; ``request_deletion`` refuses while it exists. The
online roles may insert a link and release it, never rewrite or delete it.

Revision ID: fi_0003_file_links
Revises: fi_0002_selectable_planes
Create Date: 2026-12-22
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0003_file_links"
down_revision = "fi_0002_selectable_planes"
branch_labels = None
depends_on = None

MODULE_CODE = "files"
_SCHEMA = "mod_files"


def _columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("record_type", sa.String(128), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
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
    ]


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    op.create_table(
        "file_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *_columns(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_file_links_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            ["mod_files.stored_files.tenant_id", "mod_files.stored_files.id"],
            name="fk_file_links_file",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_file_links_active_file",
        "file_links",
        ["tenant_id", "file_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.create_index(
        "ix_file_links_record",
        "file_links",
        ["tenant_id", "record_type", "record_id"],
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_files.file_links ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_files.file_links FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY file_links_tenant_isolation
            ON mod_files.file_links
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT ON mod_files.file_links TO app_user;")
    op.execute("GRANT SELECT, INSERT ON mod_files.file_links TO platform_api;")
    op.execute(
        "GRANT UPDATE (released_at, updated_at) " "ON mod_files.file_links TO app_user;"
    )
    op.execute(
        "GRANT UPDATE (released_at, updated_at) "
        "ON mod_files.file_links TO platform_api;"
    )

    if ModulePlane.PLATFORM not in planes:
        return
    op.create_table(
        "platform_file_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        *_columns(),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["mod_files.platform_stored_files.id"],
            name="fk_platform_file_links_file",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_platform_file_links_active_file",
        "platform_file_links",
        ["file_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.create_index(
        "ix_platform_file_links_record",
        "platform_file_links",
        ["record_type", "record_id"],
        schema=_SCHEMA,
    )
    op.execute("GRANT SELECT, INSERT ON mod_files.platform_file_links TO platform_api;")
    op.execute("GRANT SELECT, INSERT ON mod_files.platform_file_links TO app_admin;")
    op.execute(
        "GRANT UPDATE (released_at, updated_at) "
        "ON mod_files.platform_file_links TO platform_api;"
    )
    op.execute(
        "GRANT UPDATE (released_at, updated_at) "
        "ON mod_files.platform_file_links TO app_admin;"
    )
    op.execute("REVOKE ALL ON mod_files.platform_file_links FROM app_user;")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mod_files.platform_file_links;")
    op.execute("DROP TABLE IF EXISTS mod_files.file_links;")
