"""Half-finished step-by-step pages (``page_drafts.py``).

One new table, the company's own rows under forced row security; a person's
drafts go with the person. 0056 is reserved for the platform audit, so the chain
goes from 0055 to this.

Revision ID: 0057_page_drafts
Revises: 0055_second_step
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0057_page_drafts"
down_revision = "0055_second_step"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "page_drafts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("page", sa.String(120), nullable=False),
        sa.Column("reached", sa.Integer(), nullable=False),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_page_drafts_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "party_id", "page", name="uq_page_drafts_own"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_page_drafts_party",
        ),
    )
    op.create_index("ix_page_drafts_party_id", "page_drafts", ["party_id"])
    op.execute("ALTER TABLE public.page_drafts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.page_drafts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY page_drafts_tenant_isolation ON public.page_drafts "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON public.page_drafts TO app_user")


def downgrade() -> None:
    op.drop_table("page_drafts")
