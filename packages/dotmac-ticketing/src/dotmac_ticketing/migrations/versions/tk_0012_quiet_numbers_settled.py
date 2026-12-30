"""A quiet ticket stays quiet, numbers up to 50 characters, settled answers fixed.

ADDS ONLY. `tickets.quiet` (false by default, so rows written by ERP v2's importer
keep loading), the ticket number widened from 40 to 50 characters (a widening;
nothing is rewritten) and a trigger that refuses any change to a confirmation
that has been settled (a new round is a new row). Tenant plane for the column and
the trigger; the number is widened on both planes (the platform twin shares the
column definition).

Revision ID: tk_0012_quiet_numbers_settled
Revises: tk_0011_close_count
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0012_quiet_numbers_settled"
down_revision = "tk_0011_close_count"
branch_labels = None
depends_on = None

MODULE_CODE = "ticketing"
COMMON_REQUIRES = ("module_database_roles.v1",)
TENANT_REQUIRES = ("tenant_scope_catalog.v1",)
PLATFORM_REQUIRES: tuple[str, ...] = ()
REQUIRES = COMMON_REQUIRES + TENANT_REQUIRES + PLATFORM_REQUIRES


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    require_prerequisites(op.get_bind(), COMMON_REQUIRES)
    if ModulePlane.PLATFORM in planes:
        op.alter_column(
            "platform_tickets",
            "number",
            existing_type=sa.String(40),
            type_=sa.String(50),
            existing_nullable=False,
            schema="mod_tkt",
        )
    if ModulePlane.TENANT not in planes:
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    op.alter_column(
        "tickets",
        "number",
        existing_type=sa.String(40),
        type_=sa.String(50),
        existing_nullable=False,
        schema="mod_tkt",
    )
    op.add_column(
        "tickets",
        sa.Column("quiet", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema="mod_tkt",
    )
    op.execute(
        """
        CREATE FUNCTION mod_tkt.keep_settled_confirmation() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF OLD.state <> 'asked' THEN
                RAISE EXCEPTION 'a settled confirmation never changes'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END
        $fn$;
        """
    )
    op.execute(
        "CREATE TRIGGER ticket_confirmations_settled "
        "BEFORE UPDATE ON mod_tkt.ticket_confirmations "
        "FOR EACH ROW EXECUTE FUNCTION mod_tkt.keep_settled_confirmation();"
    )


def downgrade() -> None:
    op.execute(
        """
        DO $guard$
        BEGIN
            IF EXISTS (SELECT 1 FROM mod_tkt.tickets WHERE quiet) THEN
                RAISE EXCEPTION 'refusing to downgrade: quiet tickets exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
            IF EXISTS (SELECT 1 FROM mod_tkt.tickets WHERE length(number) > 40) THEN
                RAISE EXCEPTION 'refusing to downgrade: ticket numbers over 40 exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
        END
        $guard$;
        """
    )
    op.execute(
        "DROP TRIGGER IF EXISTS ticket_confirmations_settled "
        "ON mod_tkt.ticket_confirmations;"
    )
    op.execute("DROP FUNCTION IF EXISTS mod_tkt.keep_settled_confirmation();")
    op.execute("ALTER TABLE IF EXISTS mod_tkt.tickets DROP COLUMN IF EXISTS quiet;")
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.tickets ALTER COLUMN number TYPE varchar(40);"
    )
    op.execute(
        "ALTER TABLE IF EXISTS mod_tkt.platform_tickets "
        "ALTER COLUMN number TYPE varchar(40);"
    )
