"""A worked-out path ends by a day.

Revision ID: nt_0004_path_retired
Revises: nt_0003_link_ports
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nt_0004_path_retired"
down_revision = "nt_0003_link_ports"
branch_labels = None
depends_on = None
_SCHEMA = "mod_nettop"


def upgrade() -> None:
    op.add_column(
        "path_projections", sa.Column("retired_on", sa.Date()), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("path_projections", "retired_on", schema=_SCHEMA)
