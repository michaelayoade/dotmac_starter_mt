"""A step a job could not take because something was missing.

One new table, the company's own rows under forced row security. Nothing is
copied or filled in.

Revision ID: 0068_missing_notes
Revises: 0066_place_region
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0068_missing_notes"
down_revision = "0066_place_region"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "missing_notes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("kind", sa.String(120), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("step", sa.String(80), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_missing_notes_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "kind", "record_id", "step", name="uq_missing_notes_step"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute("ALTER TABLE public.missing_notes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.missing_notes FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY missing_notes_tenant_isolation ON public.missing_notes "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON public.missing_notes TO app_user")


def downgrade() -> None:
    op.drop_table("missing_notes")
