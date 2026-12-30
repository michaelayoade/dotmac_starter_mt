"""Skills a finished course offers, until somebody confirms them.

Revision ID: wf_0005_skill_offers
Revises: wf_0004_ends_on_a_day
Create Date: 2026-12-27

One new table.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "wf_0005_skill_offers"
down_revision = "wf_0004_ends_on_a_day"
branch_labels = None
depends_on = None
_SCHEMA = "mod_workforce"


def upgrade() -> None:
    op.create_table(
        "skill_offers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("worker_reference", sa.String(160), nullable=False),
        sa.Column("skill_id", sa.Uuid(), nullable=False),
        sa.Column("proof", sa.Uuid(), nullable=False),
        sa.Column("course", sa.String(200), nullable=False),
        sa.Column("earned_on", sa.Date(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("gave_skill_id", sa.Uuid(), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_skill_offers_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "skill_id"],
            [
                f"{_SCHEMA}.workforce_skills.tenant_id",
                f"{_SCHEMA}.workforce_skills.id",
            ],
            name="fk_skill_offers_tenant_skill",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_skill_offers_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "proof", name="uq_skill_offers_proof"),
        sa.CheckConstraint(
            "status IN ('proposed', 'confirmed', 'declined', 'withdrawn')",
            name="ck_skill_offers_status",
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_workforce.skill_offers ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_workforce.skill_offers FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY skill_offers_tenant_isolation ON mod_workforce.skill_offers "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_workforce.skill_offers TO app_user;"
    )


def downgrade() -> None:
    bind = op.get_bind()
    # so that a probe under forced row security cannot read "empty"
    bind.execute(sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)"))
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM mod_workforce.skill_offers)")):
        raise RuntimeError("cannot downgrade wf_0005: skill_offers holds rows")
    op.drop_table("skill_offers", schema=_SCHEMA)
