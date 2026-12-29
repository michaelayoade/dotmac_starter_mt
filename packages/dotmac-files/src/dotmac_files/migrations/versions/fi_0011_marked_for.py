"""A file on a record can be marked for audiences besides staff.

Tenant plane only. Every existing link is unmarked, so nothing opens.

Revision ID: fi_0011_marked_for
Revises: fi_0010_recycle_bin
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0011_marked_for"
down_revision = "fi_0010_recycle_bin"
branch_labels = None
depends_on = None
MODULE_CODE = "files"


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    op.add_column(
        "file_links",
        sa.Column("marked_for", sa.String(64), nullable=True),
        schema="mod_files",
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    # Dropping it only closes what was opened.
    op.drop_column("file_links", "marked_for", schema="mod_files")
