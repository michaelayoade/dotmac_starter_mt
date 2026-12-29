"""Old single readings, removed only where the administrator set a time
(``keep_readings_months``; 0, the start, keeps them always), and what they
take up. The database function reads that time itself (no_0007)."""

from __future__ import annotations

from time import monotonic
from typing import Final
from uuid import UUID

from dotmac_kernel.app_health import (
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.command_guard import app_function
from dotmac_kernel.keeping_times import SET_RIGHT, removal_held, times_list
from dotmac_kernel.lists import list_slot
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import APIRouter
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from dotmac_network_observability import settings
from dotmac_network_observability.models import Measurement

app_function("mod_netobs", "remove_old_readings")

BATCH: Final = 2000
#: A run goes on until nothing is left, or this long; the next one takes it up.
_SECONDS: Final = 120.0
REMOVED: Final = "network_observability.readings_removed"


def remove_old(db: Session, tenant_id: UUID) -> int:
    """In the job's own save, for the organisation the session is bound to.
    Nothing goes while a legal hold is open."""
    if db.get_bind().dialect.name != "postgresql" or removal_held(db, tenant_id):
        return 0
    removed, done, until = 0, False, monotonic() + _SECONDS
    while not done and monotonic() < until:
        found = db.scalar(
            text("SELECT mod_netobs.remove_old_readings(:batch)"), {"batch": BATCH}
        )
        removed += int(found or 0)
        done = int(found or 0) < BATCH
    if removed:  # one line a run, in the same save as what went
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            actor_id="network_observability",
            action=REMOVED,
            entity_type="network_observability.readings",
            entity_id=str(tenant_id),
            details={"removed": removed, "all_that_was_past": done},
        )
    return removed


def _lines(context: HealthContext) -> list[HealthLine]:
    months = int(
        resolve_value(
            context.db,
            settings.DOMAIN,
            settings.KEEP_MONTHS.key,
            tenant_id=context.tenant_id,
        )
    )
    oldest = context.db.scalar(
        select(func.min(Measurement.observed_at)).where(
            Measurement.tenant_id == context.tenant_id
        )
    )
    lines = [
        HealthLine(
            "readings_kept",
            "always" if months <= 0 else f"{months} months",
            WORKING,
            since=oldest,
        )
    ]
    if removal_held(context.db, context.tenant_id):
        lines.append(HealthLine("readings_held", "A legal hold is open", WORKING))
    if context.db.get_bind().dialect.name != "postgresql":
        return [*lines, HealthLine("readings_size", "", UNKNOWN)]
    rows, size = context.db.execute(
        text(
            "SELECT greatest(reltuples, 0)::bigint, "
            "pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class "
            "WHERE oid = 'mod_netobs.measurements'::regclass"
        )
    ).one()
    lines.append(HealthLine("readings_size", f"about {rows} rows, {size}", WORKING))
    if months > 0:
        # these go without ever being in an hourly line
        unsummed = context.db.scalar(
            text(
                "SELECT count(*) FROM mod_netobs.measurements m "
                "WHERE m.tenant_id = :tenant "
                "AND m.observed_at < now() - make_interval(months => :months) "
                "AND NOT EXISTS (SELECT 1 FROM mod_netobs.measurement_hours h "
                "WHERE h.tenant_id = m.tenant_id "
                "AND h.subject_ref = m.subject_ref "
                "AND h.metric_code = m.metric_code "
                "AND h.hour = date_trunc('hour', m.observed_at, 'UTC'))"
            ),
            {"tenant": context.tenant_id, "months": months},
        )
        lines.append(HealthLine("readings_unsummed", str(unsummed), WORKING))
    return lines


HEALTH_SECTION: Final = HealthSection(
    "network_observability.readings",
    LocalizedText("network_observability.health.readings", "Readings kept"),
    _lines,
    order=80,
)

TIMES_LIST, TIMES_COLUMNS = times_list(
    "network_observability.keeping_times",
    LocalizedText("network_observability.times.title", "Keeping times of readings"),
    "reading_keeping_times",
    (settings.KEEP_MONTHS,),
)
router = APIRouter(prefix="/reading-times", tags=["web"])
list_slot(router, TIMES_LIST.code, name=TIMES_LIST.route, path="", permission=SET_RIGHT)

__all__ = ["HEALTH_SECTION", "TIMES_COLUMNS", "TIMES_LIST", "remove_old", "router"]
