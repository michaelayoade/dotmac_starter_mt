"""oe_0005_start_and_faults: which hours count and what follows a taking; since
when a policy is on; why a case could not be told.

Revision ID: oe_0005_start_and_faults
Revises: oe_0004_levels
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "oe_0005_start_and_faults"
down_revision = "oe_0004_levels"
branch_labels = None
depends_on = None

_SCHEMA = "mod_escalations"
_COLUMNS = (
    ("escalation_policy_versions", "after_taken", sa.Boolean()),
    ("escalation_policy_versions", "clock", sa.String(8)),
    ("escalation_policies", "on_since", sa.DateTime(timezone=True)),
    ("escalation_policies", "summary_at", sa.DateTime(timezone=True)),
    ("escalation_instances", "fault", sa.String(200)),
)


def upgrade() -> None:
    for table, name, kind in _COLUMNS:
        op.add_column(table, sa.Column(name, kind, nullable=True), schema=_SCHEMA)


def downgrade() -> None:
    for table, name, _ in reversed(_COLUMNS):
        op.drop_column(table, name, schema=_SCHEMA)
