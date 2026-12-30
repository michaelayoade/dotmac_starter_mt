"""A visit received from another application has no installer here: it names
that application instead. One of the two is always said.

Revision ID: pa_0024_received_visits
Revises: pa_0023_known_and_answered
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pa_0024_received_visits"
down_revision = "pa_0023_known_and_answered"
branch_labels = None
depends_on = None

_S = "mod_payables"
_NAME = "ck_supplier_visits_installer"


def upgrade() -> None:
    op.add_column(
        "supplier_visits",
        sa.Column("application", sa.String(120), nullable=True),
        schema=_S,
    )
    op.alter_column("supplier_visits", "installer", nullable=True, schema=_S)
    op.create_check_constraint(
        _NAME,
        "supplier_visits",
        "installer IS NOT NULL OR application IS NOT NULL",
        schema=_S,
    )


def downgrade() -> None:
    op.drop_constraint(_NAME, "supplier_visits", schema=_S, type_="check")
    op.alter_column("supplier_visits", "installer", nullable=False, schema=_S)
    op.drop_column("supplier_visits", "application", schema=_S)
