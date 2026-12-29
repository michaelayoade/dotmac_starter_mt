"""When an approval became known here, and when "not for visits" was answered:
an answer given before an approval was known says nothing about it.

Revision ID: pa_0023_known_and_answered
Revises: pa_0022_needs_invoice
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0023_known_and_answered"
down_revision = "pa_0022_needs_invoice"
branch_labels = None
depends_on = None

_S = "mod_payables"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=True)


def upgrade() -> None:
    op.add_column("supplier_visits", _moment("known_at"), schema=_S)
    op.add_column("supplier_visit_bills", _moment("not_for_at"), schema=_S)


def downgrade() -> None:
    op.drop_column("supplier_visit_bills", "not_for_at", schema=_S)
    op.drop_column("supplier_visits", "known_at", schema=_S)
