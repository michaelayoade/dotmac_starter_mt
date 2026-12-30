"""What somebody agreed to on a hand-in is kept beside it, per channel.
Nothing is filled back: an old row says "public:agreed" in who handed it in.

Revision ID: fm_0004_agreed_channels
Revises: fm_0003_form_retired
"""

import sqlalchemy as sa

from alembic import op

revision = "fm_0004_agreed_channels"
down_revision = "fm_0003_form_retired"
branch_labels = None
depends_on = None

_SCHEMA = "mod_forms"


def upgrade() -> None:
    # the table's grants cover the new column (fm_0001)
    op.add_column(
        "form_submissions",
        sa.Column("agreed_channels", sa.String(200), nullable=False, server_default=""),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("form_submissions", "agreed_channels", schema=_SCHEMA)
