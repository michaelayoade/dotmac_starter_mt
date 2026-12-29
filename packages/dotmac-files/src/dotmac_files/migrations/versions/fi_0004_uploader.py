"""Record who uploaded a stored file.

Additive and nullable: files stored before this revision have no uploader and
are not given one.

Revision ID: fi_0004_uploader
Revises: fi_0003_file_links
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0004_uploader"
down_revision = "fi_0003_file_links"
branch_labels = None
depends_on = None

MODULE_CODE = "files"
_SCHEMA = "mod_files"


def _tables() -> tuple[str, ...]:
    if ModulePlane.PLATFORM in selected_module_planes(MODULE_CODE):
        return ("stored_files", "platform_stored_files")
    return ("stored_files",)


def upgrade() -> None:
    for table in _tables():
        op.add_column(
            table, sa.Column("uploaded_by", sa.Uuid(), nullable=True), schema=_SCHEMA
        )


def downgrade() -> None:
    for table in _tables():
        op.drop_column(table, "uploaded_by", schema=_SCHEMA)
