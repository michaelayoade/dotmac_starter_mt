"""pe_0023_ending_marks: what an ordered ending set aside, so that it can be
moved or taken back.

Revision ID: pe_0023_ending_marks
Revises: pe_0022_number_changes
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0023_ending_marks"
down_revision = "pe_0022_number_changes"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_PERIODS = "employment_periods"


def upgrade() -> None:
    for name, kind in (
        ("status_before", sa.String(20)),
        ("notice_id", sa.Uuid()),
        ("taken_back_at", sa.DateTime(timezone=True)),
        ("changed_by_id", sa.Uuid()),
        ("changed_why", sa.Text()),
    ):
        op.add_column(_PERIODS, sa.Column(name, kind), schema=_SCHEMA)
    op.add_column(
        "rota_shifts",
        sa.Column(
            "dropped_with_ending",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("rota_shifts", "dropped_with_ending", schema=_SCHEMA)
    for name in (
        "changed_why",
        "changed_by_id",
        "taken_back_at",
        "notice_id",
        "status_before",
    ):
        op.drop_column(_PERIODS, name, schema=_SCHEMA)
