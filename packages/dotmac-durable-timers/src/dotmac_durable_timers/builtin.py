"""Built-in jobs the module declares for itself: bounded retention purges.

Each runs per tenant, in the tenant RLS session, through the ordinary runner (so
it is paused, audited and dead-lettered like any other job).  It goes on in
batches until it has caught up or its time is used; what it deleted by then is
kept, and the outcome and the log say that it is behind.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Final

from dotmac_kernel.cache import PlatformScope, Scope
from dotmac_kernel.jobs import JobSpec
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from dotmac_durable_timers.jobs import JobOutcome, JobRunContext
from dotmac_durable_timers.planes import PLATFORM, Plane, plane_of
from dotmac_durable_timers.service import purge_history
from dotmac_durable_timers.tasks import FAILED

logger = logging.getLogger(__name__)

#: Finding a batch can read the whole table, whatever its size: a small one
#: spends its time on looking.
PURGE_BATCH: Final[int] = 10_000
_EVENT_PREFIX: Final[str] = "durable_timers."


def _plane(scope: Scope) -> Plane:
    return plane_of(PLATFORM if isinstance(scope, PlatformScope) else None)


def _until_caught_up(
    delete_batch: Callable[[], int], run_context: JobRunContext
) -> JobOutcome:
    ends = time.monotonic() + run_context.retention.purge_seconds
    deleted = 0
    while True:
        batch = delete_batch()
        deleted += batch
        if batch < PURGE_BATCH:
            return JobOutcome(detail=f"purged {deleted}", counters={"deleted": deleted})
        if time.monotonic() >= ends:
            logger.warning(
                "%s of %s is behind: purged %s, more may be left",
                run_context.job_code,
                run_context.tenant_id or "the platform",
                deleted,
            )
            return JobOutcome(
                detail=f"purged {deleted}, behind",
                counters={"deleted": deleted, "behind": 1},
            )


def purge_timer_history(
    session: Session, scope: Scope, run_context: JobRunContext
) -> JobOutcome:
    """Delete expired terminal timer generations, until caught up; never a
    scheduled one."""
    return _until_caught_up(
        lambda: purge_history(
            session, scope=scope, before=run_context.started_at, limit=PURGE_BATCH
        ),
        run_context,
    )


def purge_published_outbox(
    session: Session, scope: Scope, run_context: JobRunContext
) -> JobOutcome:
    """Delete this tenant's long-settled ``sent`` rows of THIS module's own
    events only (RLS-scoped), until caught up. Another module's outbox trail is
    never this module's to retain or purge (ADR-0006 ownership)."""
    events = _plane(scope).events

    kept = timedelta(seconds=run_context.retention.sent_events_seconds)
    cutoff = run_context.started_at - kept

    def delete_batch() -> int:
        doomed = (
            select(events.id)
            .where(
                or_(
                    events.event_type.startswith(_EVENT_PREFIX, autoescape=True),
                    events.event_type == "process_sign.relay.v1",
                ),
                events.status == "sent",
                events.sent_at < cutoff,
            )
            .order_by(events.sent_at)
            .limit(PURGE_BATCH)
        )
        result = session.execute(delete(events).where(events.id.in_(doomed)))
        return int(getattr(result, "rowcount", 0) or 0)

    return _until_caught_up(delete_batch, run_context)


def purge_finished_runs(
    session: Session, scope: Scope, run_context: JobRunContext
) -> JobOutcome:
    """Delete this tenant's long-ended runs, until caught up. A run whose
    outcome is unknown stays until a person has marked it checked, and is then
    kept the same time; a job failure still being recorded stays too."""
    Runs = _plane(scope).runs
    kept = timedelta(seconds=run_context.retention.ended_runs_seconds)
    cutoff = run_context.started_at - kept

    def delete_batch() -> int:
        doomed = (
            select(Runs.id)
            .where(
                Runs.finished_at.is_not(None),
                Runs.finished_at < cutoff,
                ~Runs.settling,
                or_(
                    Runs.status != FAILED,
                    ~Runs.effect_unknown,
                    Runs.checked_at < cutoff,
                ),
            )
            .order_by(Runs.finished_at)
            .limit(PURGE_BATCH)
        )
        result = session.execute(delete(Runs).where(Runs.id.in_(doomed)))
        return int(getattr(result, "rowcount", 0) or 0)

    return _until_caught_up(delete_batch, run_context)


_PURGES: Final = (
    (
        "timer_history_purge",
        "purge_timer_history",
        "Delete expired terminal timer generations.",
    ),
    (
        "published_outbox_purge",
        "purge_published_outbox",
        "Delete this module's own long-settled outbox rows.",
    ),
    (
        "finished_run_purge",
        "purge_finished_runs",
        "Delete long-ended task and job runs.",
    ),
)
#: The same purges for each plane the assembly installs.
BUILTIN_JOBS: Final[tuple[JobSpec, ...]] = tuple(
    JobSpec(
        code=f"{prefix}{code}",
        handler=f"dotmac_durable_timers.builtin:{handler}",
        plane=plane,
        interval_seconds=6 * 3600,
        description=description,
    )
    for plane, prefix in (("tenant", ""), ("platform", "platform_"))
    for code, handler, description in _PURGES
)

__all__ = [
    "BUILTIN_JOBS",
    "purge_finished_runs",
    "purge_published_outbox",
    "purge_timer_history",
]
