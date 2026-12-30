"""A campaign may repeat every day, week or month until stopped.

Revision ID: ca_0005_repeating
Revises: ca_0004_empty_until_planned
"""

import sqlalchemy as sa

from alembic import op

revision = "ca_0005_repeating"
down_revision = "ca_0004_empty_until_planned"
branch_labels = None
depends_on = None

_SCHEMA = "mod_campaigns"


def _columns() -> tuple[sa.Column[object], ...]:
    return (
        sa.Column("repeat_every", sa.String(8), nullable=True),
        sa.Column("repeat_until", sa.Date(), nullable=True),
        sa.Column("repeat_anchor", sa.DateTime(timezone=True), nullable=True),
        sa.Column("repeat_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("repeated_from", sa.Uuid(), nullable=True),
    )


def upgrade() -> None:
    for column in _columns():
        op.add_column("campaigns", column, schema=_SCHEMA)
    op.create_index(
        "ix_campaigns_tenant_next_run",
        "campaigns",
        ["tenant_id", "next_run_at"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_campaigns_tenant_next_run", "campaigns", schema=_SCHEMA)
    for column in reversed(_columns()):
        op.drop_column("campaigns", column.name, schema=_SCHEMA)
