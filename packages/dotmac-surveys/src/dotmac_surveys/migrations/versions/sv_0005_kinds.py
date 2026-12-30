"""A survey is named or anonymous.

Revision ID: sv_0005_kinds
Revises: sv_0004_sealed_link
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "sv_0005_kinds"
down_revision = "sv_0004_sealed_link"
branch_labels = None
depends_on = None

_SCHEMA = "mod_surveys"


def upgrade() -> None:
    op.add_column(
        "surveys",
        sa.Column("anonymous", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    held = op.get_bind().scalar(
        sa.text(f"SELECT count(*) FROM {_SCHEMA}.surveys WHERE anonymous")
    )
    if held:
        raise RuntimeError("anonymous surveys exist: their promise would be lost")
    op.drop_column("surveys", "anonymous", schema=_SCHEMA)
