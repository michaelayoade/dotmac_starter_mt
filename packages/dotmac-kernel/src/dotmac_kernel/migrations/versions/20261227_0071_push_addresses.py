"""Where a signed-in device takes push messages.

One new table, the company's own rows under forced row security. Nothing is
copied or filled in.

Revision ID: 0071_push_addresses
Revises: 0070_module_guard_definer
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0071_push_addresses"
down_revision = "0070_module_guard_definer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_push_addresses",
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
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("address_hash", sa.String(64), nullable=False),
        sa.Column("address_sealed", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "address_hash", name="uq_auth_push_addresses_address"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["session_id"], ["auth_sessions.id"], ondelete="CASCADE"
        ),
    )
    op.create_index(
        "ix_auth_push_addresses_party",
        "auth_push_addresses",
        ["tenant_id", "party_id"],
    )
    op.execute("ALTER TABLE public.auth_push_addresses ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.auth_push_addresses FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY auth_push_addresses_tenant_isolation "
        "ON public.auth_push_addresses "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON public.auth_push_addresses TO app_user")


def downgrade() -> None:
    op.drop_table("auth_push_addresses")
