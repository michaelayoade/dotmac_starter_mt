"""Asking the requester to confirm a fix.

ADDS ONLY. `ticket_confirmations`: one row per ticket and round; one `asked`
at a time per ticket; a settled row never changes (a new round is a new row). The
one-time link token is stored only as its SHA-256 digest, unique per tenant.

Tenant plane only: the platform plane has no twin of these tables (a named gap).
Plain columns are empty-able or carry a server default, because ERP v2's importer
writes the older tables directly. Row security is enabled and forced per table
with literal SQL (the composed gate reads this file without importing it).

Revision ID: tk_0010_confirmations
Revises: tk_0009_conversation
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0010_confirmations"
down_revision = "tk_0009_conversation"
branch_labels = None
depends_on = None

MODULE_CODE = "ticketing"
COMMON_REQUIRES = ("module_database_roles.v1",)
TENANT_REQUIRES = ("tenant_scope_catalog.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES

_SCHEMA = "mod_tkt"


def _cols() -> list[sa.Column]:
    """The columns every table here carries."""
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    ]


def _tenant_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id"],
        ["public.tenants.id"],
        ondelete="CASCADE",
        name=f"fk_{table}_tenant",
    )


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.TENANT not in planes:
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    _upgrade_tenant_plane()


def _upgrade_tenant_plane() -> None:
    op.create_table(
        "ticket_confirmations",
        *_cols(),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("asked_by_id", sa.Uuid(), nullable=True),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settled_by_kind", sa.String(16), nullable=True),
        sa.Column("settled_by_id", sa.Uuid(), nullable=True),
        sa.Column("settled_via", sa.String(16), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("token_digest", sa.String(64), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_opened_at", sa.DateTime(timezone=True), nullable=True),
        _tenant_fk("ticket_confirmations"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["mod_tkt.tickets.tenant_id", "mod_tkt.tickets.id"],
            ondelete="CASCADE",
            name="fk_ticket_confirmations_ticket",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_confirmations_id"),
        sa.UniqueConstraint(
            "tenant_id", "ticket_id", "round", name="uq_ticket_confirmations_round"
        ),
        sa.CheckConstraint(
            "state IN ('asked', 'confirmed', 'disputed', 'auto_confirmed', "
            "'withdrawn')",
            name="ck_ticket_confirmations_state",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_confirmations_one_asked",
        "ticket_confirmations",
        ["tenant_id", "ticket_id"],
        unique=True,
        postgresql_where=sa.text("state = 'asked'"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_ticket_confirmations_digest",
        "ticket_confirmations",
        ["tenant_id", "token_digest"],
        unique=True,
        postgresql_where=sa.text("token_digest IS NOT NULL"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_confirmations_due",
        "ticket_confirmations",
        ["tenant_id", "state", "due_at"],
        schema=_SCHEMA,
    )

    op.execute("ALTER TABLE mod_tkt.ticket_confirmations ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_confirmations FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_confirmations_tenant_isolation ON mod_tkt.ticket_confirmations
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_confirmations TO app_user;"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_confirmations TO platform_api;"
    )


def downgrade() -> None:
    # Refuse while the data this revision made still exists: going down would
    # delete it. Empty it on purpose first.
    op.execute(
        """
        DO $guard$
        BEGIN
        IF to_regclass('mod_tkt.ticket_confirmations') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_confirmations) THEN
            RAISE EXCEPTION 'refusing to downgrade: confirmations exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_confirmations CASCADE;")
