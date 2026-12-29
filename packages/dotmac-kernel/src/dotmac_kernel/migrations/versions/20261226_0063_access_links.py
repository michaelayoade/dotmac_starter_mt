"""A link to one record for somebody without an account.

One new table, the company's own rows under forced row security. Nothing is
deleted: a link is ended.

Revision ID: 0063_access_links
Revises: 0062_role_retired
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0063_access_links"
down_revision = "0062_role_retired"
branch_labels = None
depends_on = None


def _moment(name: str, *, needed: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not needed)


def upgrade() -> None:
    op.create_table(
        "access_links",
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
        sa.Column("purpose", sa.String(80), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("address", sa.String(320), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("made_by", sa.Uuid()),
        _moment("ends_at", needed=True),
        _moment("ended_at"),
        sa.Column("ended_reason", sa.String(40)),
        sa.Column("code_hash", sa.String(64)),
        _moment("code_until"),
        sa.Column("code_tries", sa.Integer(), nullable=False),
        sa.Column("browser_hash", sa.String(64)),
        _moment("codes_from"),
        sa.Column("codes_sent", sa.Integer(), nullable=False),
        sa.Column("wrong_total", sa.Integer(), nullable=False),
        sa.Column("session_hash", sa.String(64)),
        _moment("session_until"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_access_links_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "token_hash", name="uq_access_links_hash"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_access_links_record",
        "access_links",
        ["tenant_id", "purpose", "record_id"],
    )
    op.create_index(
        "ix_access_links_session", "access_links", ["tenant_id", "session_hash"]
    )
    op.execute("ALTER TABLE public.access_links ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.access_links FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY access_links_tenant_isolation ON public.access_links "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON public.access_links TO app_user")


def downgrade() -> None:
    op.drop_table("access_links")
