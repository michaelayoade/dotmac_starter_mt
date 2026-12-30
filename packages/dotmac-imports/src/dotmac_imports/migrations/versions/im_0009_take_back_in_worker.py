"""A take-back is asked, then carried out, and says per row what became of it.

Additive. What was taken back before has no outcome per row.

Revision ID: im_0009_take_back_in_worker
Revises: im_0008_layout_retired
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "im_0009_take_back_in_worker"
down_revision = "im_0008_layout_retired"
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
    ("import_runs", "undo_asked_at", sa.DateTime(timezone=True)),
    ("import_runs", "undo_asked_by", sa.String(120)),
    ("import_run_rows", "taken_back", sa.Boolean()),
    ("import_run_rows", "left_why", sa.String(500)),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for table, name, kind in _COLUMNS:
        op.add_column(table, sa.Column(name, kind), schema=_SCHEMA)


def downgrade() -> None:
    for table, name, _ in reversed(_COLUMNS):
        op.drop_column(table, name, schema=_SCHEMA)
