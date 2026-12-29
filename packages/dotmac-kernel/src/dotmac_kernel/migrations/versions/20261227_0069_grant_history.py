"""A grant that ends is written down: who held which role, until when, ended
by whom. One new table, the company's own rows under forced row security, added
to and read; nothing is copied or filled in, and no live right moves.

A live grant no longer goes with its person or its role: the two keys refuse, so
nothing is taken away without being written. NO ACTION, not RESTRICT: it
refuses the same, and is checked when the statement ends, so removing a whole
company (whose own key still cascades) is not stopped half way.

Revision ID: 0069_grant_history
Revises: 0068_missing_notes
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0069_grant_history"
down_revision = "0068_missing_notes"
branch_labels = None
depends_on = None

_KEYS = (("party", "parties"), ("role", "roles"))


def _grant_keys(ondelete: str | None) -> None:
    for column, target in _KEYS:
        name = f"fk_party_role_grants_tenant_{column}"
        op.drop_constraint(name, "party_role_grants", type_="foreignkey")
        op.create_foreign_key(
            name,
            "party_role_grants",
            target,
            ["tenant_id", f"{column}_id"],
            ["tenant_id", "id"],
            ondelete=ondelete,
        )


def upgrade() -> None:
    _grant_keys(None)
    op.create_table(
        "party_role_grant_history",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("grant_id", sa.Uuid(), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("role_slug", sa.String(63), nullable=False),
        sa.Column("role_name", sa.String(120), nullable=False),
        sa.Column("given_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_by", sa.Uuid()),
        sa.Column("job", sa.String(120), server_default="", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("grant_id", name="uq_party_role_grant_history_grant"),
        sa.CheckConstraint(
            "ended_by IS NOT NULL OR job <> ''",
            name="ck_party_role_grant_history_ender",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            name="fk_party_role_grant_history_party",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["roles.tenant_id", "roles.id"],
            name="fk_party_role_grant_history_role",
        ),
    )
    op.create_index(
        "ix_party_role_grant_history_party",
        "party_role_grant_history",
        ["tenant_id", "party_id"],
    )
    op.execute("ALTER TABLE public.party_role_grant_history ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.party_role_grant_history FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY party_role_grant_history_tenant_isolation "
        "ON public.party_role_grant_history "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # Added and read; never changed or removed.
    op.execute(
        "REVOKE ALL ON public.party_role_grant_history "
        "FROM PUBLIC, app_user, platform_api"
    )
    op.execute(
        "GRANT SELECT, INSERT ON public.party_role_grant_history "
        "TO app_user, platform_api"
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM public.party_role_grant_history) "
        "THEN RAISE EXCEPTION '0069: ended grants are recorded; going back "
        "would lose them'; END IF; END $$"
    )
    op.drop_table("party_role_grant_history")
    _grant_keys("CASCADE")
