"""Say which files a record holds, without another module reading our schema.

Supplies ``tenant_record_files.v1``: the recycle bin asks before it removes a
record, so that a hold on one of the record's files keeps the record.

Revision ID: fi_0008_record_files
Revises: fi_0007_tenant_audit
Create Date: 2026-12-23
"""

from __future__ import annotations

from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0008_record_files"
down_revision = "fi_0007_tenant_audit"
branch_labels = None
depends_on = None

MODULE_CODE = "files"
_SIGNATURE = "mod_files.record_file_ids(uuid, uuid[])"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.execute(
        """
        CREATE FUNCTION mod_files.record_file_ids(p_tenant uuid, p_records uuid[])
            RETURNS uuid[]
            LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $fn$
            SELECT COALESCE(pg_catalog.array_agg(l.file_id), ARRAY[]::uuid[])
              FROM mod_files.file_links l
             WHERE l.tenant_id = p_tenant AND l.record_id = ANY(p_records)
               AND (l.released_at IS NULL
                    OR l.released_at >= pg_catalog.transaction_timestamp())
        $fn$;
        """
    )
    op.execute("GRANT SELECT ON mod_files.file_links TO app_admin;")
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC;")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO app_admin;")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {_SIGNATURE};")
