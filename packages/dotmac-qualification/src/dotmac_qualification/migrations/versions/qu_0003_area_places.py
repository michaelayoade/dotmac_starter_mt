"""A coverage area may be a place instead of a drawn border.

One nullable column; going back drops it.

Revision ID: qu_0003_area_places
Revises: qu_0002_coverage
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "qu_0003_area_places"
down_revision = "qu_0002_coverage"
branch_labels = None

REQUIRES = ("places.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_qual"
_KEY = "fk_coverage_areas_place_id"


def upgrade() -> None:
    op.add_column("coverage_areas", sa.Column("place_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        _KEY,
        "coverage_areas",
        "places",
        ["tenant_id", "place_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="public",
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(_KEY, "coverage_areas", schema=_SCHEMA, type_="foreignkey")
    op.drop_column("coverage_areas", "place_id", schema=_SCHEMA)
