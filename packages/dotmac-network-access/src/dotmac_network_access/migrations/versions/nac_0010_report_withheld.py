"""A kept report says why usage may not count it, and a login when it was made.
It only adds.

Revision ID: nac_0010_report_withheld
Revises: nac_0009_one_counting_connection
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "nac_0010_report_withheld"
down_revision = "nac_0009_one_counting_connection"
branch_labels = None
depends_on = None
_SCHEMA = "mod_netaccess"


def upgrade() -> None:
    op.add_column(
        "accounting_observations",
        sa.Column("withheld", sa.String(16)),
        schema=_SCHEMA,
    )
    op.add_column(
        "access_logins",
        sa.Column("created_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("access_logins", "created_at", schema=_SCHEMA)
    op.drop_column("accounting_observations", "withheld", schema=_SCHEMA)
