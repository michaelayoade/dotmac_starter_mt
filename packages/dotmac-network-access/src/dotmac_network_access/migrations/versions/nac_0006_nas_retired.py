"""An access server link ends by a day.

Revision ID: nac_0006_nas_retired
Revises: nac_0005_login_moves
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0006_nas_retired"
down_revision = "nac_0005_login_moves"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netaccess"


def upgrade() -> None:
    op.add_column("nas_attachments", sa.Column("retired_on", sa.Date()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("nas_attachments", "retired_on", schema=_SCHEMA)
