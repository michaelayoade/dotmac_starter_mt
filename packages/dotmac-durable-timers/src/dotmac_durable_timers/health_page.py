"""Background jobs, for the administrator's health page: how many failed at
their last run and how many stopped. Counts and states only."""

from __future__ import annotations

from dotmac_kernel.app_health import (
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_durable_timers.models import JobState

TITLE = LocalizedText("durable_timers.health.jobs", "Background jobs")


def _jobs(context: HealthContext) -> list[HealthLine]:
    def count(*where: object) -> int:
        return (
            context.db.scalar(
                select(func.count())
                .select_from(JobState)
                .where(JobState.tenant_id == context.tenant_id, *where)  # type: ignore[arg-type]
            )
            or 0
        )

    if not count():
        return [HealthLine("jobs", "no run yet", UNKNOWN)]
    failed = count(JobState.last_outcome == "failed")
    stopped = count(JobState.last_outcome == "dead_letter")
    return [
        HealthLine("failed", str(failed), NOT_WORKING if failed else WORKING),
        HealthLine("stopped", str(stopped), NOT_WORKING if stopped else WORKING),
    ]


JOBS = HealthSection(
    "durable_timers.jobs",
    TITLE,
    _jobs,
    order=40,
    page="staff:list",
    alarm="workday",
)

__all__ = ["JOBS", "TITLE"]
