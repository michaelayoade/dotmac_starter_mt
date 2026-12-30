"""tk_0016_record_removal: a removed ticket is deleted with all that is its own.

Revision ID: tk_0016_record_removal
Revises: tk_0015_recycle_bin
"""

from __future__ import annotations

from dotmac_kernel.migrations.recycle_bin import (
    declare_removal,
    withdraw_removal,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "tk_0016_record_removal"
down_revision = "tk_0015_recycle_bin"
branch_labels = None

MODULE_CODE = "ticketing"
_SCHEMA = "mod_tkt"
TENANT_REQUIRES = ("record_removal.v1",)
REQUIRES = TENANT_REQUIRES

depends_on = resolve_depends_on(
    TENANT_REQUIRES if ModulePlane.TENANT in selected_module_planes(MODULE_CODE) else ()
)

_CHILDREN = (
    ("ticket_mentions", "ticket_id"),
    ("ticket_comments", "ticket_id"),
    ("ticket_changes", "ticket_id"),
    ("ticket_confirmations", "ticket_id"),
    ("ticket_people", "ticket_id"),
    ("ticket_links", "ticket_id"),
    ("ticket_relations", "ticket_id"),
    ("ticket_relations", "other_id"),
)


# Only the kernel's removal function, and only for a ticket in the bin.


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    require_prerequisites(op.get_bind(), TENANT_REQUIRES)
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_tkt.refuse_history_change() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
       AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
    THEN
        RETURN OLD;
    END IF;
    IF TG_OP = 'DELETE' AND current_user = 'app_admin' AND pg_trigger_depth() = 1
       AND COALESCE(current_setting('app.removing_record', true), '') <> ''
       AND EXISTS (SELECT 1 FROM mod_tkt.tickets t
                    WHERE t.id = OLD.ticket_id AND t.deleted_at IS NOT NULL)
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'ticket history is append-only'
        USING ERRCODE = 'insufficient_privilege';
END
$fn$;
        """
    )
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_tkt.keep_settled_confirmation() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'a settled confirmation never changes'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
       AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
    THEN
        RETURN OLD;
    END IF;
    IF TG_OP = 'DELETE' AND current_user = 'app_admin' AND pg_trigger_depth() = 1
       AND COALESCE(current_setting('app.removing_record', true), '') <> ''
       AND EXISTS (SELECT 1 FROM mod_tkt.tickets t
                    WHERE t.id = OLD.ticket_id AND t.deleted_at IS NOT NULL)
    THEN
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
    declare_removal("tickets", schema=_SCHEMA, children=_CHILDREN, number="number")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes(MODULE_CODE):
        return
    withdraw_removal(schema=_SCHEMA, record_table="tickets")
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_tkt.refuse_history_change() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
       AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'ticket history is append-only'
        USING ERRCODE = 'insufficient_privilege';
END
$fn$;
        """
    )
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_tkt.keep_settled_confirmation() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'a settled confirmation never changes'
            USING ERRCODE = 'check_violation';
    END IF;
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
       AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
    THEN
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
