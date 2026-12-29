"""A settled confirmation is never deleted either.

ADDS ONLY (replaces one trigger function and the trigger on the same table).
The trigger from tk_0012 refused an UPDATE of a settled confirmation; a DELETE
went through. It now covers both, and a TRUNCATE too. A tenant's own removal
still cascades through (the same exception as the ticket history). Tenant plane only (the table is there).

Revision ID: tk_0013_settled_never_deleted
Revises: tk_0012_quiet_numbers_settled
Create Date: 2026-12-21
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0013_settled_never_deleted"
down_revision = "tk_0012_quiet_numbers_settled"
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
    if ModulePlane.TENANT not in planes:
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION mod_tkt.keep_settled_confirmation()
            RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF TG_OP = 'TRUNCATE' THEN
                RAISE EXCEPTION 'a settled confirmation never changes'
                    USING ERRCODE = 'check_violation';
            END IF;
            -- The only way through: a tenant being removed. The cascade deletes
            -- run nested inside the foreign key's own trigger, and by then the
            -- tenant row itself is gone. A nested delete while the tenant still
            -- exists (any other trigger or function) is refused like the rest.
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
               AND NOT EXISTS (
                   SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id
               ) THEN
                RETURN OLD;
            END IF;
            IF OLD.state <> 'asked' THEN
                RAISE EXCEPTION 'a settled confirmation never changes'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END
        $fn$;
        """
    )
    op.execute(
        "DROP TRIGGER IF EXISTS ticket_confirmations_settled "
        "ON mod_tkt.ticket_confirmations;"
    )
    op.execute(
        "CREATE TRIGGER ticket_confirmations_settled "
        "BEFORE UPDATE OR DELETE ON mod_tkt.ticket_confirmations "
        "FOR EACH ROW EXECUTE FUNCTION mod_tkt.keep_settled_confirmation();"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS ticket_confirmations_no_truncate "
        "ON mod_tkt.ticket_confirmations;"
    )
    op.execute(
        "CREATE TRIGGER ticket_confirmations_no_truncate "
        "BEFORE TRUNCATE ON mod_tkt.ticket_confirmations "
        "FOR EACH STATEMENT EXECUTE FUNCTION mod_tkt.keep_settled_confirmation();"
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS ticket_confirmations_no_truncate "
        "ON mod_tkt.ticket_confirmations;"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS ticket_confirmations_settled "
        "ON mod_tkt.ticket_confirmations;"
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION mod_tkt.keep_settled_confirmation()
            RETURNS trigger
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
