"""A request says what it asks for, and has an answer the reseller reads.

Revision ID: rm_0003_request_answer
Revises: rm_0002_requests_and_ending
"""

import sqlalchemy as sa

from alembic import op

revision = "rm_0003_request_answer"
down_revision = "rm_0002_requests_and_ending"
branch_labels = None
depends_on = None

_SCHEMA = "mod_reseller"
_TABLE = "reseller_requests"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("asks_for", sa.String(30), nullable=False, server_default="new"),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE, sa.Column("reseller_answer", sa.Text(), nullable=True), schema=_SCHEMA
    )

    op.add_column(
        _TABLE, sa.Column("ended_on", sa.Date(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        _TABLE, sa.Column("ended_why", sa.String(200), nullable=True), schema=_SCHEMA
    )


def downgrade() -> None:
    op.drop_column(_TABLE, "ended_why", schema=_SCHEMA)
    op.drop_column(_TABLE, "ended_on", schema=_SCHEMA)
    op.drop_column(_TABLE, "reseller_answer", schema=_SCHEMA)
    op.drop_column(_TABLE, "asks_for", schema=_SCHEMA)
