"""A day from which a record is retired; it stays.

Revision ID: wa_0003_property_retired
Revises: wa_0002_session_digest
"""

import sqlalchemy as sa

from alembic import op

revision = "wa_0003_property_retired"
down_revision = "wa_0002_session_digest"
branch_labels = None
depends_on = None

_SCHEMA = "mod_webanalytics"


def upgrade() -> None:
    op.add_column(
        "analytics_properties",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("analytics_properties", "retired_on", schema=_SCHEMA)
