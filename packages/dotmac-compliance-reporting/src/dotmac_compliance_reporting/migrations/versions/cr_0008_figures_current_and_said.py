"""Received figures no longer current; what a shared figure last said.

Revision ID: cr_0008_figures_current_and_said
Revises: cr_0007_figures_between_apps
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "cr_0008_figures_current_and_said"
down_revision = "cr_0007_figures_between_apps"
branch_labels = None
depends_on = None

_S = "mod_compliance"


_SAID = (("said_value", 40), ("said_currency", 3), ("said_earlier", 40))


def upgrade() -> None:
    op.add_column("other_figures", sa.Column("last_known_on", sa.Date()), schema=_S)
    for name, size in _SAID:
        op.add_column("figure_shares", sa.Column(name, sa.String(size)), schema=_S)

    for table in ("figure_shares", "other_figures"):
        op.add_column(
            table,
            sa.Column("worked_out_at", sa.DateTime(timezone=True)),
            schema=_S,
        )
        op.add_column(table, sa.Column("books_seen_to", sa.Date()), schema=_S)


def downgrade() -> None:
    for table in ("figure_shares", "other_figures"):
        op.drop_column(table, "books_seen_to", schema=_S)
        op.drop_column(table, "worked_out_at", schema=_S)
    for name, _size in _SAID:
        op.drop_column("figure_shares", name, schema=_S)
    op.drop_column("other_figures", "last_known_on", schema=_S)
