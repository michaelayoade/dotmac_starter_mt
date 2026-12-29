"""Sessions gain an idle end, renewal and what the person sees; one-time links
and holds (``sessions.py``, ``one_time_links.py``, ``access_holds.py``).

Sessions made before this keep their fixed end: the new columns are NULL, so
nobody is signed out by the upgrade. The two new tables are the company's own
rows under forced row security. No role or grant is changed, and no hold exists
until somebody places one.

Revision ID: 0054_sessions
Revises: 0053_settle_save_mark
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0054_sessions"
down_revision = "0053_settle_save_mark"
branch_labels = None
depends_on = None


def _moment(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


_SESSION_COLUMNS = (
    ("last_seen_at", sa.DateTime(timezone=True)),
    ("idle_expires_at", sa.DateTime(timezone=True)),
    ("previous_token_hash", sa.String(64)),
    ("token_rotated_at", sa.DateTime(timezone=True)),
    ("ip", sa.String(64)),
    ("user_agent", sa.String(400)),
    ("revoked_reason", sa.String(40)),
)


_PLATFORM_COLUMNS = (
    ("last_seen_at", sa.DateTime(timezone=True)),
    ("idle_expires_at", sa.DateTime(timezone=True)),
    ("previous_token_hash", sa.String(64)),
    ("token_rotated_at", sa.DateTime(timezone=True)),
)


def _owned(table: str, *columns: sa.schema.SchemaItem) -> None:
    """Own id with company, the person in the same company, row security."""
    op.create_table(
        table,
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
        *columns,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_party",
        ),
    )
    op.create_index(f"ix_{table}_party_id", table, ["party_id"])
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON public.{table} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON public.{table} TO app_user")


def upgrade() -> None:
    for name, kind in _SESSION_COLUMNS:
        op.add_column("auth_sessions", sa.Column(name, kind, nullable=True))
    op.create_index(
        "ix_auth_sessions_previous_token_hash",
        "auth_sessions",
        ["previous_token_hash"],
    )
    _owned(
        "one_time_links",
        sa.Column("purpose", sa.String(40), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("stamp", sa.String(64), nullable=False),
        _moment("expires_at", nullable=False),
        _moment("used_at"),
        _moment("superseded_at"),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.UniqueConstraint("tenant_id", "token_hash", name="uq_one_time_links_hash"),
    )
    _owned(
        "access_holds",
        sa.Column("read_only", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(400), nullable=False),
        _moment("starts_at", nullable=False),
        _moment("ends_at"),
        _moment("lifted_at"),
        sa.Column("placed_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint("ends_at > starts_at", name="ck_access_holds_order"),
    )
    # A role's own session limits. No row: the company's settings.
    op.create_table(
        "session_role_limits",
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
        sa.Column("role_slug", sa.String(63), nullable=False),
        sa.Column("idle_minutes", sa.Integer(), nullable=True),
        sa.Column("longest_minutes", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_session_role_limits_tenant_id_id"
        ),
        sa.UniqueConstraint("tenant_id", "role_slug", name="uq_session_role_limits"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute("ALTER TABLE public.session_role_limits ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.session_role_limits FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY session_role_limits_tenant_isolation "
        "ON public.session_role_limits "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON public.session_role_limits TO app_user"
    )
    # Who made an API key, so it ends when that person leaves.
    op.add_column(
        "machine_credentials", sa.Column("made_by_party_id", sa.Uuid(), nullable=True)
    )
    # Operators' sessions: idle end and renewal, as for staff.
    for name, kind in _PLATFORM_COLUMNS:
        op.add_column("platform_sessions", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    # Ended sessions stay ended (`revoked_at`), and a dropped link opens nothing.
    # A running hold would be lost: refuse rather than let the person back in.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM public.access_holds "
        "WHERE lifted_at IS NULL AND (ends_at IS NULL OR ends_at > now())) THEN "
        "RAISE EXCEPTION 'lift the running holds first'; END IF; END $$"
    )
    for name, _kind in reversed(_PLATFORM_COLUMNS):
        op.drop_column("platform_sessions", name)
    op.drop_column("machine_credentials", "made_by_party_id")
    op.drop_table("session_role_limits")
    op.drop_table("access_holds")
    op.drop_table("one_time_links")
    op.drop_index("ix_auth_sessions_previous_token_hash", table_name="auth_sessions")
    for name, _kind in reversed(_SESSION_COLUMNS):
        op.drop_column("auth_sessions", name)
