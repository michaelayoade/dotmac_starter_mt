"""pe_0007_shift_published: a shift remembers that it was published, so the
person still sees it once cancelled.

Revision ID: pe_0007_shift_published
Revises: pe_0006_rota_patterns
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0007_shift_published"
down_revision = "pe_0006_rota_patterns"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"


def upgrade() -> None:
    op.add_column(
        "rota_shifts",
        sa.Column(
            "was_published", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.execute(
        "UPDATE mod_people.rota_shifts SET was_published = true "
        "WHERE status = 'published'"
    )


def downgrade() -> None:
    op.drop_column("rota_shifts", "was_published", schema=_SCHEMA)
