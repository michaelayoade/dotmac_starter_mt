"""A policy rule names one of the organisation's roles: its slug, 80 characters.

A longer value stops the upgrade; nothing is cut.

Revision ID: ex_0010_rule_names_a_role
Revises: ex_0009_no_requests
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "ex_0010_rule_names_a_role"
down_revision = "ex_0009_no_requests"
branch_labels = None
depends_on = None

_TABLE = "expense_policy_rules"
_SCHEMA = "mod_expenses"


def upgrade() -> None:
    op.alter_column(
        _TABLE,
        "applicability_key",
        type_=sa.String(80),
        existing_type=sa.String(200),
        existing_nullable=True,
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.alter_column(
        _TABLE,
        "applicability_key",
        type_=sa.String(200),
        existing_type=sa.String(80),
        existing_nullable=True,
        schema=_SCHEMA,
    )
