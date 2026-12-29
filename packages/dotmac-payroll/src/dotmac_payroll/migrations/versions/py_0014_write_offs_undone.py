"""py_0014_write_offs_undone: how often a loan's write-off was taken back.

Revision ID: py_0014_write_offs_undone
Revises: py_0013_month_figures
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0014_write_offs_undone"
down_revision = "py_0013_month_figures"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"


def upgrade() -> None:
    op.add_column(
        "loans",
        sa.Column(
            "write_offs_undone", sa.Integer(), server_default="0", nullable=False
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("loans", "write_offs_undone", schema=_SCHEMA)
