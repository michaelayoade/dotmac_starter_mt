"""A material request keeps who asked.

Revision ID: iv_0007_who_asked
Revises: iv_0006_returned_pieces
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "iv_0007_who_asked"
down_revision = "iv_0006_returned_pieces"
branch_labels = None
REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_inventory"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        "material_requests",
        sa.Column("asked_by_ref", sa.String(36), nullable=True),
        schema=_S,
    )


def downgrade() -> None:
    op.drop_column("material_requests", "asked_by_ref", schema=_S)
