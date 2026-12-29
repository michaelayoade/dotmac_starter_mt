"""A day from which a record is retired; it stays.

Revision ID: fm_0003_form_retired
Revises: fm_0002_openings
"""

import sqlalchemy as sa

from alembic import op

revision = "fm_0003_form_retired"
down_revision = "fm_0002_openings"
branch_labels = None
depends_on = None

_SCHEMA = "mod_forms"


def upgrade() -> None:
    op.add_column(
        "forms",
        sa.Column("retired_on", sa.Date(), nullable=True),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("forms", "retired_on", schema=_SCHEMA)
