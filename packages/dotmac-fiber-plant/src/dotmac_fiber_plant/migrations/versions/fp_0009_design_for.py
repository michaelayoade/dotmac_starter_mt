"""The record a design is drawn for.

The key from a plant change to its design is made by fp_0008, with its column.

Revision ID: fp_0009_design_for
Revises: fp_0008_designs_tests
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0009_design_for"
down_revision = "fp_0008_designs_tests"
branch_labels = None
depends_on = None
_SCHEMA = "mod_fiber"


def upgrade() -> None:
    op.add_column("designs", sa.Column("request_ref", sa.String(80)), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("designs", "request_ref", schema=_SCHEMA)
