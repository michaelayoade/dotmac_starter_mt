"""The event a survey goes out on.

Revision ID: sv_0006_send_when
Revises: sv_0005_kinds
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sv_0006_send_when"
down_revision = "sv_0005_kinds"
branch_labels = None
depends_on = None

_SCHEMA = "mod_surveys"


def upgrade() -> None:
    op.add_column(
        "surveys",
        sa.Column("send_when", sa.String(20), nullable=False, server_default="never"),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("surveys", "send_when", schema=_SCHEMA)
