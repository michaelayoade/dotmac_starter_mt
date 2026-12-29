"""A lead keeps which quote was last sent for it, for what is expected of it.
An added column; a quote sent before counts by the lead's own expected value.

Revision ID: sa_0019_open_quote
Revises: sa_0018_measured_facts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sa_0019_open_quote"
down_revision = "sa_0018_measured_facts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_sales"


def upgrade() -> None:
    op.add_column("leads", sa.Column("open_quote_id", sa.Uuid()), schema=_SCHEMA)


def downgrade() -> None:
    op.drop_column("leads", "open_quote_id", schema=_SCHEMA)
