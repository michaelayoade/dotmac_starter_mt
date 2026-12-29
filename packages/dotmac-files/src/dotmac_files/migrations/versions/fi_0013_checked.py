"""When each stored file was last looked at, whether it is lost, and what the
check of each storage found.

Tenant plane only. A file kept before this has never been checked.

Revision ID: fi_0013_checked
Revises: fi_0012_file_places
Create Date: 2026-12-27
"""

from __future__ import annotations

from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0013_checked"
down_revision = "fi_0012_file_places"
branch_labels = None
depends_on = None
MODULE_CODE = "files"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.execute(
        """
        ALTER TABLE mod_files.stored_files
            ADD COLUMN checked_at timestamptz,
            ADD COLUMN tried_at timestamptz,
            ADD COLUMN lost_at timestamptz,
            ADD COLUMN lost_by uuid,
            ADD COLUMN lost_reason varchar(500),
            ADD CONSTRAINT ck_stored_files_lost_together CHECK (
                (lost_at IS NULL) = (lost_by IS NULL)
                AND (lost_at IS NULL) = (lost_reason IS NULL)
            );
        CREATE INDEX ix_stored_files_tenant_tried
            ON mod_files.stored_files (tenant_id, tried_at);

        CREATE TABLE mod_files.storage_checks (
            id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL
                REFERENCES public.tenants (id) ON DELETE CASCADE,
            provider_code varchar(32) NOT NULL,
            trouble varchar(16) NOT NULL DEFAULT '',
            trouble_since timestamptz,
            confirmed_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT uq_storage_checks_code UNIQUE (tenant_id, provider_code)
        );
        ALTER TABLE mod_files.storage_checks ENABLE ROW LEVEL SECURITY;
        ALTER TABLE mod_files.storage_checks FORCE ROW LEVEL SECURITY;
        CREATE POLICY storage_checks_tenant_isolation ON mod_files.storage_checks
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        GRANT SELECT, INSERT, UPDATE ON mod_files.storage_checks TO app_user;
        """
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.execute(
        """
        DROP TABLE mod_files.storage_checks;
        DROP INDEX mod_files.ix_stored_files_tenant_tried;
        ALTER TABLE mod_files.stored_files
            DROP CONSTRAINT ck_stored_files_lost_together,
            DROP COLUMN checked_at,
            DROP COLUMN tried_at,
            DROP COLUMN lost_at,
            DROP COLUMN lost_by,
            DROP COLUMN lost_reason;
        -- a damaged file was one that could be opened and refused
        UPDATE mod_files.stored_files SET state = 'available'
            WHERE state = 'damaged';
        """
    )
