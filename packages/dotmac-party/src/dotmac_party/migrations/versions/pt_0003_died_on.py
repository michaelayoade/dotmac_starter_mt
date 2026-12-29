"""The day somebody died, so nothing is sent to them. One added column.

Revision ID: pt_0003_died_on
Revises: pt_0002_identity_contacts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pt_0003_died_on"
down_revision = "pt_0002_identity_contacts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_party"


def upgrade() -> None:
    op.add_column("party_identity", sa.Column("died_on", sa.Date()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("party_identity", "died_on", schema=_SCHEMA)
