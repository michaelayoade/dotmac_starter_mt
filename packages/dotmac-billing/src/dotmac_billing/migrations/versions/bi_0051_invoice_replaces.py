"""On an invoice, the time between a backup and the pause after it, for one made
for something begun before (D-1795).

Revision ID: bi_0051_invoice_replaces
Revises: bi_0050_made_from_record

Two empty columns. No row changes. The kernel's table of restores, which an
issue asks, is required and proven.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "bi_0051_invoice_replaces"
down_revision = "bi_0050_made_from_record"
branch_labels = None

MODULE_CODE = "billing"
COMMON_REQUIRES = ("app_restores.v1",)

depends_on = resolve_depends_on(COMMON_REQUIRES, module=MODULE_CODE)

_SCHEMA = "mod_billing"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    for column in ("replaces_from", "replaces_until"):
        op.add_column(
            "documents",
            sa.Column(column, sa.DateTime(timezone=True), nullable=True),
            schema=_SCHEMA,
        )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("billing"):
        return
    for column in ("replaces_until", "replaces_from"):
        op.drop_column("documents", column, schema=_SCHEMA)
