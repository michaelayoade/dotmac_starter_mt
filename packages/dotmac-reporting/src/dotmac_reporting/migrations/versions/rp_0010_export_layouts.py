"""An export's layout version, further parts, file name and audience.

``audience`` is who asked: staff, as every record so far was.

``saw_all`` holds the "sees all" rights a file was made with.

Downgrade is refused while an export with a layout, parts or such a right is kept: without
them a waiting one would be written without them, and a stored one handed out
without the rights of its parts.

Revision ID: rp_0010_export_layouts
Revises: rp_0009_file_layouts
"""

from __future__ import annotations

from alembic import op

revision = "rp_0010_export_layouts"
down_revision = "rp_0009_file_layouts"
branch_labels = None
depends_on = None
T = "mod_reporting.export_records"


def upgrade() -> None:
    op.execute(f"""ALTER TABLE {T}
        ADD COLUMN layout_code varchar(120),
        ADD COLUMN layout_version integer,
        ADD COLUMN parts jsonb,
        ADD COLUMN file_name varchar(200),
        ADD COLUMN audience varchar(20) NOT NULL DEFAULT 'staff',
        ADD COLUMN saw_all jsonb""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM mod_reporting.export_records WHERE state <> 'expired'
                   AND (layout_code IS NOT NULL OR parts IS NOT NULL
                        OR saw_all IS NOT NULL)) THEN
            RAISE EXCEPTION 'exports with a layout, parts or see-all rights are kept';
        END IF;
    END $$""")
    op.execute(f"""ALTER TABLE {T}
        DROP COLUMN layout_code,
        DROP COLUMN layout_version,
        DROP COLUMN parts,
        DROP COLUMN file_name,
        DROP COLUMN audience,
        DROP COLUMN saw_all""")
