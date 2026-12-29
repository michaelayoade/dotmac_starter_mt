"""A withdrawn availability ends and stays as history.

Revision ID: wf_0003_availability_ends
Revises: wf_0002_assignment_rules
Create Date: 2026-12-26

Adds one empty-able column. The same times may be said again after a
withdrawal, so their uniqueness holds among standing rows only.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wf_0003_availability_ends"
down_revision = "wf_0002_assignment_rules"
branch_labels = None
depends_on = None
_SCHEMA = "mod_workforce"
_TABLE = "workforce_availability"
_NAME = "uq_workforce_availability_tenant_worker_window"
_COLUMNS = ["tenant_id", "worker_reference", "starts_at", "ends_at"]


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        schema=_SCHEMA,
    )
    op.drop_constraint(_NAME, _TABLE, schema=_SCHEMA, type_="unique")
    op.create_index(
        _NAME,
        _TABLE,
        _COLUMNS,
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("withdrawn_at IS NULL"),
    )


def downgrade() -> None:
    # Fails, and changes nothing, while the same times are both withdrawn and said.
    op.drop_index(_NAME, table_name=_TABLE, schema=_SCHEMA)
    op.create_unique_constraint(_NAME, _TABLE, _COLUMNS, schema=_SCHEMA)
    op.drop_column(_TABLE, "withdrawn_at", schema=_SCHEMA)
