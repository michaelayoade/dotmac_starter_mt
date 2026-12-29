"""Asking to withdraw a request to another application's store.

Revision ID: iv_0022_store_request_withdrawal
Revises: iv_0021_store_request_answers
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0022_store_request_withdrawal"
down_revision = "iv_0021_store_request_answers"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"
_COLUMNS = (("store_requests", "withdraw_reason"), ("store_request_shares", "withdraw"))


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, name in _COLUMNS:
        op.add_column(table, sa.Column(name, sa.String(300), nullable=True), schema=_S)


def downgrade() -> None:
    for table, name in _COLUMNS:
        op.drop_column(table, name, schema=_S)
