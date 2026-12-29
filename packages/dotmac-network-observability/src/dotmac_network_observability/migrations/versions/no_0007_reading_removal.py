"""One way to remove old single readings, once their hour is summed.

The app login still may not change or remove a reading. Removal is this function
only, run with its owner's rights: it reads the organisation and the time the
administrator set itself, so nothing it is handed decides what goes.

Revision ID: no_0007_reading_removal
Revises: no_0006_never_answered
Create Date: 2026-12-27
"""

from __future__ import annotations

from dotmac_kernel.command_guard import function_statements
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "no_0007_reading_removal"
down_revision = "no_0006_never_answered"
branch_labels = None
REQUIRES = ("tenant_settings.v1",)
depends_on = resolve_depends_on(REQUIRES)

_TRIGGER = "netobs_measurements_append_only"
_REMOVE = "mod_netobs.remove_old_readings(integer)"


def _trigger(function: str) -> str:
    return (
        f"CREATE TRIGGER {_TRIGGER} BEFORE UPDATE OR DELETE ON "
        "mod_netobs.measurements FOR EACH ROW EXECUTE FUNCTION "
        f"mod_netobs.{function}()"
    )


#: A setting of the organisation, else of the installation; else its default.
_SETTING = """
CREATE FUNCTION mod_netobs.reading_setting(named text, otherwise integer)
RETURNS integer LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp AS $function$
  SELECT coalesce((
    SELECT CASE WHEN value_text ~ '^[0-9]{1,6}$' THEN value_text::integer END
    FROM public.domain_settings
    WHERE domain = 'network_monitoring' AND key = named AND is_active
      AND (
        (scope_kind = 'tenant' AND tenant_id = public.app_current_tenant_id())
        OR scope_kind = 'platform'
      )
    ORDER BY (scope_kind = 'tenant') DESC
    LIMIT 1
  ), otherwise)
$function$
"""

_FUNCTION = """
CREATE FUNCTION mod_netobs.remove_old_readings(batch integer)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $function$
DECLARE
  organisation uuid := public.app_current_tenant_id();
  months integer := mod_netobs.reading_setting('keep_readings_months', 0);
  single_days integer := mod_netobs.reading_setting('keep_readings_days', 14);
  hourly_days integer := mod_netobs.reading_setting('keep_hours_days', 365);
  wanted integer := least(greatest(batch, 0), 10000);
  cut timestamptz;
  unsummed timestamptz;
  summed integer;
  other integer;
BEGIN
  -- 0: kept always, which is how every installation starts
  IF organisation IS NULL OR months <= 0 THEN
    RETURN 0;
  END IF;
  -- never younger than the days single readings are kept; whole hours only
  cut := date_trunc('hour', least(
    now() - make_interval(months => months),
    now() - make_interval(days => single_days)
  ), 'UTC');
  -- what is in no sum goes only past the longer of the two times and a day
  unsummed := least(
    cut, now() - make_interval(days => greatest(single_days, hourly_days) + 1)
  );
  -- whole summed hours at once, so what is left of an hour is all of it
  WITH hours AS (
    SELECT m.subject_ref, m.metric_code,
      date_trunc('hour', m.observed_at, 'UTC') AS hour,
      count(*) AS there,
      -- the newest of each device, figure and source always stays
      bool_and(EXISTS (
        SELECT 1 FROM mod_netobs.measurements newer
        WHERE newer.tenant_id = organisation
          AND newer.subject_ref = m.subject_ref
          AND newer.metric_code = m.metric_code
          AND newer.source_ref = m.source_ref
          AND newer.observed_at > m.observed_at
      )) AS none_newest
    FROM mod_netobs.measurements m
    WHERE m.tenant_id = organisation AND m.observed_at < cut
    GROUP BY 1, 2, 3
  ), summed_hours AS (
    SELECT h.subject_ref, h.metric_code, h.hour,
      sum(h.there) OVER (ORDER BY h.hour, h.subject_ref, h.metric_code)
        - h.there AS before
    FROM hours h
    JOIN mod_netobs.measurement_hours s
      ON s.tenant_id = organisation
      AND s.subject_ref = h.subject_ref
      AND s.metric_code = h.metric_code
      AND s.hour = h.hour
      AND s.readings >= h.there
    WHERE h.none_newest
  )
  DELETE FROM mod_netobs.measurements m USING summed_hours h
  WHERE h.before < wanted
    AND m.tenant_id = organisation
    AND m.subject_ref = h.subject_ref
    AND m.metric_code = h.metric_code
    AND m.observed_at >= h.hour
    AND m.observed_at < h.hour + interval '1 hour';
  GET DIAGNOSTICS summed = ROW_COUNT;
  DELETE FROM mod_netobs.measurements WHERE id IN (
    SELECT m.id FROM mod_netobs.measurements m
    WHERE m.tenant_id = organisation AND m.observed_at < unsummed
      AND EXISTS (
        SELECT 1 FROM mod_netobs.measurements newer
        WHERE newer.tenant_id = organisation
          AND newer.subject_ref = m.subject_ref
          AND newer.metric_code = m.metric_code
          AND newer.source_ref = m.source_ref
          AND newer.observed_at > m.observed_at
      )
    ORDER BY m.observed_at
    LIMIT greatest(wanted - summed, 0)
  );
  GET DIAGNOSTICS other = ROW_COUNT;
  RETURN summed + other;
END
$function$
"""

#: A DELETE passes only as the table's owner, which the app login never is
#: outside the function above. No session setting opens it.
_GUARD = """
CREATE FUNCTION mod_netobs.refuse_reading_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $function$
BEGIN
  -- depth 1: a statement of its own, not a company's row taking its readings
  IF TG_OP = 'DELETE' AND pg_trigger_depth() = 1 AND current_user = (
    SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = TG_RELID
  ) THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'Network observation evidence is append-only'
    USING ERRCODE = '55000';
END
$function$
"""


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.execute(_SETTING)
    op.execute(_FUNCTION)
    op.execute(_GUARD)
    for statement in function_statements(
        "mod_netobs.reading_setting(text, integer)", app=False
    ):
        op.execute(statement)
    for statement in function_statements(_REMOVE, app=True):
        op.execute(statement)
    op.execute(f"DROP TRIGGER {_TRIGGER} ON mod_netobs.measurements")
    op.execute(_trigger("refuse_reading_change"))


def downgrade() -> None:
    op.execute(f"DROP TRIGGER {_TRIGGER} ON mod_netobs.measurements")
    op.execute(_trigger("refuse_evidence_mutation"))
    op.execute("DROP FUNCTION mod_netobs.refuse_reading_change()")
    op.execute(f"DROP FUNCTION {_REMOVE}")
    op.execute("DROP FUNCTION mod_netobs.reading_setting(text, integer)")
