"""Stored files can go to the recycle bin.

Tenant plane only: the control plane has no bin. A stored file gets the
deletion marks; its links and holds follow it. ``removed_objects`` holds the
bytes of removed files until the purge deletes them. Also the index the files
list is read by.

Revision ID: fi_0010_recycle_bin
Revises: fi_0009_several_links
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.recycle_bin import (
    add_deletion_marks,
    add_follow_policy,
    declare_removal,
    remove_deletion_marks,
    remove_follow_policy,
    withdraw_removal,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "fi_0010_recycle_bin"
down_revision = "fi_0009_several_links"
branch_labels = None

MODULE_CODE = "files"
_SCHEMA = "mod_files"
TENANT_REQUIRES = ("record_removal.v1",)

depends_on = resolve_depends_on((), module=MODULE_CODE, tenant=TENANT_REQUIRES)

_CHILDREN = (("file_links", "file_id"), ("file_holds", "file_id"))


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.create_index(
        "ix_stored_files_tenant_created",
        "stored_files",
        ["tenant_id", "created_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_stored_files_tenant_use",
        "stored_files",
        ["tenant_id", "use_code"],
        schema=_SCHEMA,
    )
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    add_deletion_marks("stored_files", schema=_SCHEMA)
    for table, column in _CHILDREN:
        add_follow_policy(table, schema=_SCHEMA, column=column, parent="stored_files")

    stamp = sa.DateTime(timezone=True)
    op.create_table(
        "removed_objects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("provider_code", sa.String(32), nullable=False),
        sa.Column("storage_key", sa.String(500), nullable=False),
        sa.Column("use_code", sa.String(128), nullable=True),
        sa.Column("created_at", stamp, server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", stamp, server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_removed_objects_tenant",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_removed_objects_tenant_id",
        "removed_objects",
        ["tenant_id"],
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_files.removed_objects ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_files.removed_objects FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY removed_objects_tenant_isolation
            ON mod_files.removed_objects
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for role in ("app_user", "platform_api"):
        op.execute(
            f"GRANT SELECT, INSERT, DELETE ON mod_files.removed_objects TO {role};"
        )
        # The purge locks a row before it deletes the object.
        op.execute(f"GRANT UPDATE (updated_at) ON mod_files.removed_objects TO {role};")

    declare_removal("stored_files", schema=_SCHEMA, children=_CHILDREN)


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    # Dropping the marks would show every deleted file again, and dropping the
    # queue would forget bytes that still have to go.
    op.execute(
        """
        DO $guard$
        BEGIN
            IF EXISTS (SELECT 1 FROM mod_files.stored_files WHERE deleted_at IS NOT NULL)
               OR EXISTS (SELECT 1 FROM mod_files.removed_objects)
            THEN
                RAISE EXCEPTION 'refusing to downgrade: deleted files exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
        END
        $guard$;
        """
    )
    withdraw_removal(schema=_SCHEMA, record_table="stored_files")
    op.drop_table("removed_objects", schema=_SCHEMA)
    for table, column in _CHILDREN:
        remove_follow_policy(table, schema=_SCHEMA, column=column)
    remove_deletion_marks("stored_files", schema=_SCHEMA)
    op.drop_index(
        "ix_stored_files_tenant_created", table_name="stored_files", schema=_SCHEMA
    )
    op.drop_index(
        "ix_stored_files_tenant_use", table_name="stored_files", schema=_SCHEMA
    )
