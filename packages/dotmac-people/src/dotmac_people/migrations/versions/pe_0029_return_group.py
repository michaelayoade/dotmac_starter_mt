"""The return group of a job title.

Revision ID: pe_0029_return_group
Revises: pe_0028_staff_share_department
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0029_return_group"
down_revision = "pe_0028_staff_share_department"
branch_labels = None
depends_on = None

_S = "mod_people"


def upgrade() -> None:
    op.add_column("designations", sa.Column("return_group", sa.String(40)), schema=_S)


def downgrade() -> None:
    op.drop_column("designations", "return_group", schema=_S)
