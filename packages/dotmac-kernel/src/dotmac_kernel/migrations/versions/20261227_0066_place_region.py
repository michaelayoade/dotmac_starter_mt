"""A place says which region of ours it is in; empty allowed.

Revision ID: 0066_place_region
Revises: 0067_role_rights
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0066_place_region"
down_revision = "0067_role_rights"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("places", sa.Column("region_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_places_region_id",
        "places",
        "regions",
        ["tenant_id", "region_id"],
        ["tenant_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_places_region_id", "places", ["tenant_id", "region_id"])


def downgrade() -> None:
    held = sa.table("places", sa.column("region_id"))
    used = (
        op.get_bind()
        .execute(sa.select(sa.func.count()).where(held.c.region_id.is_not(None)))
        .scalar_one()
    )
    if used:
        raise RuntimeError(f"{used} place(s) would lose their region")
    op.drop_index("ix_places_region_id", table_name="places")
    op.drop_constraint("fk_places_region_id", "places", type_="foreignkey")
    op.drop_column("places", "region_id")
