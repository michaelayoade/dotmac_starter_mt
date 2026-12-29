"""Reasons as tenant data, and one settings row per tenant.

ADDS ONLY. `ticket_reasons` (code, label, the statuses it may accompany,
position, active, core) and `ticket_settings` (typed columns with the module's
defaults, one row per tenant).

Tenant plane only: the platform plane has no twin of these tables (a named gap).
Plain columns are empty-able or carry a server default, because ERP v2's importer
writes the older tables directly. Row security is enabled and forced per table
with literal SQL (the composed gate reads this file without importing it).

Revision ID: tk_0007_reasons_settings
Revises: tk_0006_categories
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "tk_0007_reasons_settings"
down_revision = "tk_0006_categories"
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
        "ticket_reasons",
        *_cols(),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("statuses", postgresql.JSONB(), nullable=False),
        sa.Column(
            "position", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_core", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        _tenant_fk("ticket_reasons"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_ticket_reasons_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_reasons_tenant_id_id"),
        sa.CheckConstraint(
            "jsonb_typeof(statuses) = 'array' AND jsonb_array_length(statuses) > 0",
            name="ck_ticket_reasons_statuses",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "ticket_settings",
        *_cols(),
        sa.Column(
            "confirmation_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "confirmation_hours",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("24"),
        ),
        sa.Column(
            "auto_confirm", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column(
            "confirmation_link_hours",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("24"),
        ),
        sa.Column(
            "waiting_reason_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "cancel_reason_required",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "category_required", sa.String(12), nullable=False, server_default="never"
        ),
        sa.Column(
            "description_internal_default",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "duplicate_warn", sa.Integer(), nullable=False, server_default=sa.text("55")
        ),
        sa.Column(
            "duplicate_likely",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("80"),
        ),
        sa.Column(
            "duplicate_candidates",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("20"),
        ),
        sa.Column(
            "duplicate_shown", sa.Integer(), nullable=False, server_default=sa.text("5")
        ),
        sa.Column(
            "duplicate_block", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "duplicate_weights",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "bulk_limit", sa.Integer(), nullable=False, server_default=sa.text("100")
        ),
        sa.Column(
            "labels",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        _tenant_fk("ticket_settings"),
        sa.UniqueConstraint("tenant_id", name="uq_ticket_settings_tenant"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ticket_settings_tenant_id_id"),
        sa.CheckConstraint(
            "category_required IN ('never', 'requesters', 'always')",
            name="ck_ticket_settings_category_required",
        ),
        schema=_SCHEMA,
    )

    op.execute("ALTER TABLE mod_tkt.ticket_reasons ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_reasons FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_reasons_tenant_isolation ON mod_tkt.ticket_reasons
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_reasons TO app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_reasons TO platform_api;"
    )
    op.execute("ALTER TABLE mod_tkt.ticket_settings ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_tkt.ticket_settings FORCE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY ticket_settings_tenant_isolation ON mod_tkt.ticket_settings
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_settings TO app_user;")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_settings TO platform_api;"
    )


def downgrade() -> None:
    # Refuse while the data this revision made still exists: going down would
    # delete it. Empty it on purpose first.
    op.execute(
        """
        DO $guard$
        BEGIN
        IF to_regclass('mod_tkt.ticket_reasons') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_reasons) THEN
            RAISE EXCEPTION 'refusing to downgrade: reasons exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        IF to_regclass('mod_tkt.ticket_settings') IS NOT NULL AND EXISTS (SELECT 1 FROM mod_tkt.ticket_settings) THEN
            RAISE EXCEPTION 'refusing to downgrade: settings exist' USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_settings CASCADE;")
    op.execute("DROP TABLE IF EXISTS mod_tkt.ticket_reasons CASCADE;")
