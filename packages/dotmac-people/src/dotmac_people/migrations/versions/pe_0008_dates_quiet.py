"""pe_0008_dates_quiet: a person may switch off that colleagues hear their
birthday and anniversary.

Revision ID: pe_0008_dates_quiet
Revises: pe_0007_shift_published
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0008_dates_quiet"
down_revision = "pe_0007_shift_published"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"


def upgrade() -> None:
    op.add_column(
        "employees",
        sa.Column(
            "dates_quiet", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("employees", "dates_quiet", schema=_SCHEMA)
