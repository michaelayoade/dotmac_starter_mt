"""Customer care's acceptance of a new service.

Revision ID: se_0009_acceptance
Revises: se_0008_stop_why
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0009_acceptance"
down_revision = "se_0008_stop_why"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"
_TABLE = "service_instances"


def upgrade() -> None:
    for column in (
        sa.Column("acceptance", sa.String(15)),
        sa.Column("acceptance_at", sa.DateTime(timezone=True)),
        sa.Column("acceptance_by", sa.String(160)),
        sa.Column("acceptance_words", sa.String(500)),
    ):
        op.add_column(_TABLE, column, schema=_SCHEMA)


def downgrade() -> None:
    for name in (
        "acceptance_words",
        "acceptance_by",
        "acceptance_at",
        "acceptance",
    ):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
