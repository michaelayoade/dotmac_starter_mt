"""A request may ask for an add-on.

Revision ID: sch_0004_add_on_requests
Revises: sch_0003_typed_moves
Create Date: 2026-12-27
"""

from __future__ import annotations

from alembic import op

revision = "sch_0004_add_on_requests"
down_revision = "sch_0003_typed_moves"
branch_labels = None
depends_on = None

_SCHEMA = "mod_servicechanges"
_TABLE = "service_change_requests"
_NAME = "ck_service_change_requests_change_type"
_BEFORE = "'PLAN_CHANGE', 'RELOCATION', 'VACATION_HOLD', 'VACATION_RESUME'"


def _allow(values: str) -> None:
    op.drop_constraint(_NAME, _TABLE, schema=_SCHEMA, type_="check")
    op.create_check_constraint(
        _NAME, _TABLE, f"change_type IN ({values})", schema=_SCHEMA
    )


def upgrade() -> None:
    _allow(f"{_BEFORE}, 'ADD_ON'")


def downgrade() -> None:
    # refused by the database while a request for an add-on is kept
    _allow(_BEFORE)
