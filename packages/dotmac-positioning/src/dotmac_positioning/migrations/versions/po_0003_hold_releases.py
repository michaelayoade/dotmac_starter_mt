"""Keep that an observation hold was released: when, by whom and why.

No key to the observation: it may be pruned once nothing holds it. Releases made
before this revision are not known and nothing is guessed.

Revision ID: po_0003_hold_releases
Revises: po_0002_observation_holds
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "po_0003_hold_releases"
down_revision = "po_0002_observation_holds"
branch_labels = None
depends_on = None

_SCHEMA = "mod_pos"


def upgrade() -> None:
    op.create_table(
        "observation_hold_releases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("observation_id", sa.Uuid(), nullable=False),
        sa.Column("hold_ref", sa.String(128), nullable=False),
        sa.Column("placed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_by", sa.String(160), nullable=False),
        sa.Column("reason", sa.String(255), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_observation_hold_releases_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_observation_hold_releases_id"),
        schema=_SCHEMA,
    )
    op.execute(
        "ALTER TABLE mod_pos.observation_hold_releases ENABLE ROW LEVEL SECURITY;"
    )
    op.execute(
        "ALTER TABLE mod_pos.observation_hold_releases FORCE ROW LEVEL SECURITY;"
    )
    op.execute(
        "CREATE POLICY observation_hold_releases_tenant_isolation "
        "ON mod_pos.observation_hold_releases "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute("GRANT SELECT, INSERT ON mod_pos.observation_hold_releases TO app_user;")


def downgrade() -> None:
    op.drop_table("observation_hold_releases", schema=_SCHEMA)
