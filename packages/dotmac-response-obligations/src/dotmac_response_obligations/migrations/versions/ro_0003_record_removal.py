"""ro_0003_record_removal: clocks of a removed record go with it, finished ones too.

Revision ID: ro_0003_record_removal
Revises: ro_0002_clock_rework
"""

from __future__ import annotations

from dotmac_kernel.migrations.recycle_bin import (
    declare_subject_rows,
    withdraw_subject_rows,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "ro_0003_record_removal"
down_revision = "ro_0002_clock_rework"
branch_labels = None

_SCHEMA = "mod_sla"
REQUIRES = ("record_removal.v1",)

depends_on = resolve_depends_on(REQUIRES)

# Replaces the two delete guards, adding the kernel's removal function.


def _allow_removal() -> None:
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_sla.refuse_observation_mutation() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_admin' AND pg_trigger_depth() = 1
       AND COALESCE(current_setting('app.removing_record', true), '') <> ''
    THEN
        RETURN OLD;
    END IF;
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
       AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'response obligation observations are append-only'
        USING ERRCODE = 'insufficient_privilege';
END
$fn$;
        """
    )
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_sla.refuse_finished_clock_delete() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_admin' AND pg_trigger_depth() = 1
       AND COALESCE(current_setting('app.removing_record', true), '') <> ''
    THEN
        RETURN OLD;
    END IF;
    IF OLD.status IN ('MET', 'BREACHED', 'ENDED', 'CANCELLED')
       AND NOT (
           pg_trigger_depth() > 1
           AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
       ) THEN
        RAISE EXCEPTION 'the facts and the result of a finished clock are kept'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN OLD;
END
$fn$;
        """
    )


def _refuse_removal() -> None:
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_sla.refuse_observation_mutation() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1
       AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'response obligation observations are append-only'
        USING ERRCODE = 'insufficient_privilege';
END
$fn$;
        """
    )
    op.execute(
        """
CREATE OR REPLACE FUNCTION mod_sla.refuse_finished_clock_delete() RETURNS trigger
    LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
BEGIN
    IF OLD.status IN ('MET', 'BREACHED', 'ENDED', 'CANCELLED')
       AND NOT (
           pg_trigger_depth() > 1
           AND NOT EXISTS (SELECT 1 FROM public.tenants WHERE id = OLD.tenant_id)
       ) THEN
        RAISE EXCEPTION 'the facts and the result of a finished clock are kept'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN OLD;
END
$fn$;
        """
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _allow_removal()
    for table in ("sla_observations", "sla_clock_pauses"):
        declare_subject_rows(
            table,
            schema=_SCHEMA,
            column="clock_id",
            step=1,
            via=("sla_clocks", "subject_reference"),
        )
    declare_subject_rows(
        "sla_clocks", schema=_SCHEMA, column="subject_reference", step=2
    )


def downgrade() -> None:
    withdraw_subject_rows(schema=_SCHEMA)
    _refuse_removal()
