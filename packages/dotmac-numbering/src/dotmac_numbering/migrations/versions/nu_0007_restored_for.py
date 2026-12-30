"""A counter keeps the restore it has moved for. Additive, no new right.

Empty: it has moved for none, which is every counter of a database that was
never restored.

Revision ID: nu_0007_restored_for
Revises: nu_0006_tenant_settings
Create Date: 2026-12-28
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "nu_0007_restored_for"
down_revision = "nu_0006_tenant_settings"
branch_labels = None

MODULE_CODE = "numbering"
COMMON_REQUIRES = ("app_restores.v1",)

depends_on = resolve_depends_on(COMMON_REQUIRES, module=MODULE_CODE)

_TABLES = {
    ModulePlane.TENANT: "series_counters",
    ModulePlane.PLATFORM: "platform_series_counters",
}


def upgrade() -> None:
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    for plane, table in _TABLES.items():
        if plane in selected_module_planes(MODULE_CODE):
            op.add_column(
                table,
                sa.Column("restored_for", sa.String(length=64)),
                schema="mod_numbering",
            )


def downgrade() -> None:
    for plane, table in _TABLES.items():
        if plane in selected_module_planes(MODULE_CODE):
            op.drop_column(table, "restored_for", schema="mod_numbering")
