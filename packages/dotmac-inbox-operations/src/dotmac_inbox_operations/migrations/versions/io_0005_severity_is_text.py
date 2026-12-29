"""An offline disposition's escalation severity is a word, not a number.

``io_0004`` made the column an integer while the model, the contract and the
service hold text (``HIGH`` when none is named), so PostgreSQL refused the row.
Every value kept is written out as text. Going back refuses a value that is not a
number, and then changes nothing.

Revision ID: io_0005_severity_is_text
Revises: io_0004_availability_transfers
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "io_0005_severity_is_text"
down_revision = "io_0004_availability_transfers"
branch_labels = None
depends_on = None

_TABLE = "inbox_offline_dispositions"


def upgrade() -> None:
    op.alter_column(
        _TABLE,
        "escalation_severity",
        existing_type=sa.Integer(),
        type_=sa.String(40),
        postgresql_using="escalation_severity::text",
        schema="mod_inbox_ops",
    )


def downgrade() -> None:
    op.alter_column(
        _TABLE,
        "escalation_severity",
        existing_type=sa.String(40),
        type_=sa.Integer(),
        postgresql_using="escalation_severity::integer",
        schema="mod_inbox_ops",
    )
