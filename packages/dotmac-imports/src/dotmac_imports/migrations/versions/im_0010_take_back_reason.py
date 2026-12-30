"""A take-back says why it was asked and why one was dropped, and keeps the
versions the person was shown.

Additive. What was taken back before has no reason.

Revision ID: im_0010_take_back_reason
Revises: im_0009_take_back_in_worker
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "im_0010_take_back_reason"
down_revision = "im_0009_take_back_in_worker"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tenant_settings.v1",
    "tenant_audit_log.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_imports"
_COLUMNS = (
    ("import_runs", "undo_reason", sa.String(500)),
    ("import_runs", "undo_said", sa.String(500)),
    ("import_run_rows", "seen", postgresql.JSONB()),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, name, kind in _COLUMNS:
        op.add_column(table, sa.Column(name, kind), schema=_SCHEMA)


def downgrade() -> None:
    for table, name, _ in reversed(_COLUMNS):
        op.drop_column(table, name, schema=_SCHEMA)
