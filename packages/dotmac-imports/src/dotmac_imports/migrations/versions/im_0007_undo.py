"""An applied import can be undone once: when, by whom, and the two counts.

Revision ID: im_0007_undo
Revises: im_0006_layouts_and_places
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "im_0007_undo"
down_revision = "im_0006_layouts_and_places"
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
    ("undone_at", sa.DateTime(timezone=True)),
    ("undone_by", sa.String(120)),
    ("taken_back", sa.Integer()),
    ("left_in_place", sa.Integer()),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for name, kind in _COLUMNS:
        op.add_column("import_runs", sa.Column(name, kind), schema=_SCHEMA)


def downgrade() -> None:
    for name, _ in reversed(_COLUMNS):
        op.drop_column("import_runs", name, schema=_SCHEMA)
