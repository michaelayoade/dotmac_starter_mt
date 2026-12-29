"""Services that should be on again while the network isn't told.

Revision ID: se_0005_put_back
Revises: se_0004_former_holders
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "se_0005_put_back"
down_revision = "se_0004_former_holders"
branch_labels = None
depends_on = None

_SCHEMA = "mod_services"
_TABLE = "service_instances"
_INDEX = "ix_service_instances_put_back"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "put_back_due", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        schema=_SCHEMA,
    )
    op.add_column(
        _TABLE,
        sa.Column("put_back_done_at", sa.DateTime(timezone=True)),
        schema=_SCHEMA,
    )
    op.create_index(_INDEX, _TABLE, ["tenant_id", "put_back_due"], schema=_SCHEMA)


def downgrade() -> None:
    op.drop_index(_INDEX, _TABLE, schema=_SCHEMA)
    op.drop_column(_TABLE, "put_back_done_at", schema=_SCHEMA)
    op.drop_column(_TABLE, "put_back_due", schema=_SCHEMA)
