"""An outage says what it could not see behind, in words, where no customer was
found.

Revision ID: na_0003_unknown_behind
Revises: na_0002_outage_facts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "na_0003_unknown_behind"
down_revision = "na_0002_outage_facts"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netassure"


def upgrade() -> None:
    op.add_column(
        "incidents", sa.Column("unknown_behind", sa.String(400)), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column("incidents", "unknown_behind", schema=_SCHEMA)
