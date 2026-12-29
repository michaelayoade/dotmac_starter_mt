"""The second sign-in step: authenticators, recovery codes, single-use rows,
remembered devices and role rules (``second_factor.py``); the same for
operators; and portal sign-in (``portal_auth.py``).

Every table is the company's own under forced row security. The two
``sealed_value`` columns are sealed under the app key and guarded like the
others. No role, grant or account is changed, and nobody is enrolled: a person
who must use the step signs in again and enrols with an enrolment code, which
whoever runs the server can always make
(``python -m dotmac_staff_workspace.signin.server_commands``).

Revision ID: 0055_second_step
Revises: 0054_sessions
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0055_second_step"
down_revision = "0054_sessions"
branch_labels = None
depends_on = None


def _moment(name: str, *, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _hash(name: str) -> sa.Column:
    return sa.Column(name, sa.String(64), nullable=False)


def _owned(
    table: str,
    grants: str,
    *columns: sa.schema.SchemaItem,
    party: bool = True,
) -> None:
    """Own id with company, the person in the same company, row security."""
    person: list[sa.schema.SchemaItem] = []
    if party:
        person = [
            sa.Column("party_id", sa.Uuid(), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id", "party_id"],
                ["parties.tenant_id", "parties.id"],
                ondelete="CASCADE",
                name=f"fk_{table}_party",
            ),
        ]
    op.create_table(
        table,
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
        *person,
        *columns,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute(f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON public.{table} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT {grants} ON public.{table} TO app_user")


def _guard(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON public.{table} "
        "FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('sealed_value')"
    )


def upgrade() -> None:
    every = "SELECT, INSERT, UPDATE, DELETE"
    op.add_column("auth_sessions", _moment("second_step_at"))
    op.add_column(
        "auth_sessions", sa.Column("second_step_device", sa.Boolean(), nullable=True)
    )
    _owned(
        "second_factors",
        every,
        sa.Column("sealed_value", sa.Text(), nullable=True),
        _moment("confirmed_at"),
        sa.Column("last_step", sa.BigInteger(), nullable=True),
        _hash("stamp"),
        sa.Column("failed_attempts", sa.Integer(), server_default="0", nullable=False),
        _moment("locked_until"),
        sa.UniqueConstraint("tenant_id", "party_id", name="uq_second_factors_party"),
    )
    _guard("second_factors")
    _owned(
        "second_factor_recovery_codes",
        every,
        sa.Column("factor_id", sa.Uuid(), nullable=False),
        _hash("code_hash"),
        _moment("used_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "factor_id"],
            ["second_factors.tenant_id", "second_factors.id"],
            ondelete="CASCADE",
            name="fk_second_factor_recovery_codes_factor",
        ),
        party=False,
    )
    op.create_index(
        "ix_second_factor_recovery_codes_factor_id",
        "second_factor_recovery_codes",
        ["factor_id"],
    )
    _owned(
        "second_step_tickets",
        every,
        sa.Column("kind", sa.String(20), nullable=False),
        _hash("token_hash"),
        _hash("stamp"),
        _moment("expires_at", nullable=False),
        _moment("used_at"),
        sa.Column("sealed_value", sa.Text(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "token_hash", name="uq_second_step_tickets_hash"
        ),
    )
    _guard("second_step_tickets")
    _owned(
        "second_step_devices",
        "SELECT, INSERT, UPDATE",
        _hash("token_hash"),
        _hash("stamp"),
        _moment("expires_at", nullable=False),
        _moment("ended_at"),
        sa.UniqueConstraint(
            "tenant_id", "token_hash", name="uq_second_step_devices_hash"
        ),
    )
    for table in ("second_step_tickets", "second_step_devices"):
        op.create_index(f"ix_{table}_party_id", table, ["party_id"])
    _owned(
        "second_step_role_rules",
        every,
        sa.Column("role_slug", sa.String(63), nullable=False),
        sa.Column("rule", sa.String(10), nullable=False),
        sa.UniqueConstraint("tenant_id", "role_slug", name="uq_second_step_role_rules"),
        sa.CheckConstraint(
            "rule IN ('required', 'off')", name="ck_second_step_role_rules_rule"
        ),
        party=False,
    )
    _platform()
    _portal()
    _outside_sign_in()


def _portal() -> None:
    """Portal sign-in (``portal_auth``), apart from staff in every table."""
    owned = "SELECT, INSERT, UPDATE"
    _owned(
        "portal_accesses",
        owned,
        sa.Column("audience", sa.String(20), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default="true", nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "party_id", "audience", name="uq_portal_accesses_audience"
        ),
        sa.UniqueConstraint(
            "tenant_id", "audience", "email", name="uq_portal_accesses_email"
        ),
    )

    def access(table: str) -> tuple[sa.schema.SchemaItem, ...]:
        return (
            sa.Column("access_id", sa.Uuid(), nullable=False),
            sa.ForeignKeyConstraint(
                ["tenant_id", "access_id"],
                ["portal_accesses.tenant_id", "portal_accesses.id"],
                ondelete="CASCADE",
                name=f"fk_{table}_access",
            ),
        )

    _owned(
        "portal_sessions",
        owned,
        *access("portal_sessions"),
        _hash("token_hash"),
        _moment("expires_at", nullable=False),
        _moment("idle_expires_at", nullable=False),
        _moment("last_seen_at", nullable=False),
        _moment("revoked_at"),
        sa.Column("user_agent", sa.String(400), nullable=True),
        _moment("second_step_at"),
        sa.Column("previous_token_hash", sa.String(64), nullable=True),
        _moment("token_rotated_at"),
        sa.UniqueConstraint("tenant_id", "token_hash", name="uq_portal_sessions_hash"),
    )
    _owned(
        "portal_links",
        owned,
        *access("portal_links"),
        _hash("token_hash"),
        _hash("stamp"),
        _moment("expires_at", nullable=False),
        _moment("used_at"),
        sa.UniqueConstraint("tenant_id", "token_hash", name="uq_portal_links_hash"),
    )
    _owned(
        "portal_second_factors",
        owned,
        *access("portal_second_factors"),
        sa.Column("sealed_value", sa.Text(), nullable=True),
        _moment("confirmed_at"),
        sa.Column("last_step", sa.BigInteger(), nullable=True),
        sa.Column("failed_attempts", sa.Integer(), server_default="0", nullable=False),
        _moment("locked_until"),
        sa.Column("recovery_hashes", sa.JSON(), nullable=True),
        sa.Column("code_hash", sa.String(64), nullable=True),
        _moment("code_expires_at"),
        sa.Column("pending_hash", sa.String(64), nullable=True),
        _moment("pending_expires_at"),
        sa.Column("stamp", sa.String(64), nullable=False),
        sa.UniqueConstraint("tenant_id", "access_id", name="uq_portal_factors_access"),
    )
    _guard("portal_second_factors")
    for column in ("previous_token_hash",):
        op.create_index(f"ix_portal_sessions_{column}", "portal_sessions", [column])
    op.create_index(
        "ix_portal_second_factors_pending_hash",
        "portal_second_factors",
        ["pending_hash"],
    )
    op.create_index(
        "ix_portal_second_factors_party_id", "portal_second_factors", ["party_id"]
    )
    for table in ("portal_accesses", "portal_sessions", "portal_links"):
        op.create_index(f"ix_{table}_party_id", table, ["party_id"])
    for table in ("portal_sessions", "portal_links"):
        op.create_index(f"ix_{table}_access_id", table, ["access_id"])


def _outside_sign_in() -> None:
    _owned(
        "external_sign_in_states",
        "SELECT, INSERT, DELETE",
        sa.Column("state_id", sa.String(128), nullable=False),
        sa.Column("nonce", sa.String(128), nullable=False),
        sa.Column("code_verifier_secret_sealed", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.String(600), nullable=False),
        sa.Column("return_to", sa.String(600), nullable=False),
        sa.Column("issued_at", sa.BigInteger(), nullable=False),
        _moment("expires_at", nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "state_id", name="uq_external_sign_in_states_state"
        ),
        party=False,
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_code_verifier_secret_sealed BEFORE INSERT "
        "OR UPDATE ON public.external_sign_in_states FOR EACH ROW EXECUTE FUNCTION "
        "public.app_key_guard('code_verifier_secret_sealed')"
    )


def _platform_table(table: str, *columns: sa.schema.SchemaItem) -> None:
    """An operators' table: no company, no row security, the platform role only."""
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), nullable=False),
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
    )
    op.execute(f"REVOKE ALL ON public.{table} FROM PUBLIC, app_user")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{table} "
        "TO platform_api, app_admin"
    )


def _admin(table: str) -> tuple[sa.schema.SchemaItem, ...]:
    return (
        sa.Column("admin_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["platform_admins.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_admin",
        ),
    )


def _platform() -> None:
    op.add_column("platform_sessions", _moment("second_step_at"))
    _platform_table(
        "platform_second_factors",
        *_admin("platform_second_factors"),
        sa.Column("sealed_value", sa.Text(), nullable=True),
        _moment("confirmed_at"),
        sa.Column("last_step", sa.BigInteger(), nullable=True),
        _hash("stamp"),
        sa.Column("failed_attempts", sa.Integer(), server_default="0", nullable=False),
        _moment("locked_until"),
        sa.UniqueConstraint("admin_id", name="uq_platform_second_factors_admin"),
    )
    _guard("platform_second_factors")
    _platform_table(
        "platform_second_factor_recovery_codes",
        sa.Column("factor_id", sa.Uuid(), nullable=False),
        _hash("code_hash"),
        _moment("used_at"),
        sa.ForeignKeyConstraint(
            ["factor_id"],
            ["platform_second_factors.id"],
            ondelete="CASCADE",
            name="fk_platform_second_factor_recovery_codes_factor",
        ),
    )
    _platform_table(
        "platform_second_step_tickets",
        *_admin("platform_second_step_tickets"),
        sa.Column("kind", sa.String(20), nullable=False),
        _hash("token_hash"),
        _hash("stamp"),
        _moment("expires_at", nullable=False),
        _moment("used_at"),
        sa.Column("sealed_value", sa.Text(), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_platform_second_step_tickets_hash"),
    )
    _guard("platform_second_step_tickets")


def downgrade() -> None:
    op.drop_table("external_sign_in_states")
    for table in (
        "portal_second_factors",
        "portal_links",
        "portal_sessions",
        "portal_accesses",
    ):
        op.drop_table(table)
    for table in (
        "platform_second_step_tickets",
        "platform_second_factor_recovery_codes",
        "platform_second_factors",
    ):
        op.drop_table(table)
    op.drop_column("platform_sessions", "second_step_at")
    # Authenticators are dropped with their tables: everybody enrols again.
    for table in (
        "second_step_role_rules",
        "second_step_devices",
        "second_step_tickets",
        "second_factor_recovery_codes",
        "second_factors",
    ):
        op.drop_table(table)
    op.drop_column("auth_sessions", "second_step_device")
    op.drop_column("auth_sessions", "second_step_at")
