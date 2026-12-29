"""Which connection holds the bytes of a file kept in a connected bucket.

Tenant plane only. A file kept before this has no line and is looked for in the
bucket chosen now.

Revision ID: fi_0012_file_places
Revises: fi_0011_marked_for
Create Date: 2026-12-27
"""

from __future__ import annotations

from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0012_file_places"
down_revision = "fi_0011_marked_for"
branch_labels = None
depends_on = None
MODULE_CODE = "files"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.execute(
        """
        CREATE TABLE mod_files.file_places (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            storage_key varchar(500) NOT NULL,
            connection_id uuid NOT NULL,
            CONSTRAINT uq_file_places_key UNIQUE (tenant_id, storage_key)
        );
        ALTER TABLE mod_files.file_places ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_files.file_places FORCE ROW LEVEL SECURITY;
        CREATE POLICY file_places_tenant_isolation ON mod_files.file_places
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, DELETE ON mod_files.file_places TO app_user;
        """
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.execute("DROP TABLE mod_files.file_places;")
