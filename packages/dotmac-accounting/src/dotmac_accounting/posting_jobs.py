"""JobSpecs and handlers of the posting intake (GAP-7 A2).

Two tenant-plane jobs, both ``concurrency='single'`` (the kernel contract), both
idempotent and safe to redeliver:

* ``posting_intake.retry``: re-evaluates waiting rows (and unreconciled opening
  seals) every minute, in partition and sequence order, and raises stale-waiting
  observations. Rows heal themselves; there is no staff queue.
* ``posting_intake.rescan_windows``: pulls producer UTC-day summaries through the
  per-owner ``WindowSummarySource`` (T1) in rolling batches
  (``rescan_batch``), missing days first, then unreconciled days, then days not
  checked within ``rescan_days`` and newer than ``resummarize_days``. Across
  deployments (T2) summaries are pushed to ``reconcile_window`` instead and this
  job finds nothing to pull.

Handlers read the assembly runtime bound by ``bind_posting_runtime`` at startup;
an unbound runtime fails the job loudly (dead-letter), never silently.

The handler contract is ``handler(session, scope, run_context) -> JobOutcome``
and ``JobOutcome`` belongs to the runner package, which a module never imports
(ADR-0006 s2). The handler therefore builds the outcome from the class that
defines the ``run_context`` the runner handed it.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from typing import Any, Final

from dotmac_kernel.jobs import JobSpec
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import PeriodStatus
from dotmac_accounting.models import FiscalPeriod, PostingIntakeWindow
from dotmac_accounting.posting_engine import make_ctx, retry_due
from dotmac_accounting.posting_health import (
    ObservationCode,
    ObservationSeverity,
    PostingObservation,
    emit,
)
from dotmac_accounting.posting_runtime import (
    PostingRuntime,
    SummaryInvalid,
    coerce_window_summary,
    is_enabled,
)
from dotmac_accounting.posting_windows import aware, day_bounds, reconcile_window

_RUNTIME: PostingRuntime | None = None


class PostingRuntimeNotBound(RuntimeError):
    """A posting job ran before the assembly called ``bind_posting_runtime``."""


def bind_posting_runtime(runtime: PostingRuntime) -> None:
    global _RUNTIME
    _RUNTIME = runtime


def unbind_posting_runtime() -> None:
    global _RUNTIME
    _RUNTIME = None


def _runtime() -> PostingRuntime:
    if _RUNTIME is None:
        raise PostingRuntimeNotBound("bind_posting_runtime was never called")
    return _RUNTIME


def _outcome(run_context: Any, detail: str, counters: dict[str, int]) -> Any:
    runner_module = sys.modules[type(run_context).__module__]
    return runner_module.JobOutcome(detail=detail, counters=counters)


def rescan_windows(db: Session, scope: Any, runtime: PostingRuntime) -> int:
    """Pull and reconcile up to ``rescan_batch`` producer day-summaries."""
    ctx = make_ctx(db, scope, runtime)
    settings, now = ctx.settings, ctx.now
    tenant_id = ctx.tenant_id
    done = 0
    pulled = 0
    for owner in sorted(runtime.window_sources):
        if pulled >= settings.rescan_batch:
            break
        if not is_enabled(db, tenant_id, owner):
            continue
        source = runtime.window_sources[owner]
        today = now.date()
        start = max(
            settings.history_floor, today - timedelta(days=settings.resummarize_days)
        )
        earliest_open = db.scalar(
            select(FiscalPeriod.start_date)
            .where(
                FiscalPeriod.tenant_id == tenant_id,
                FiscalPeriod.status.in_((PeriodStatus.OPEN, PeriodStatus.REOPENED)),
            )
            .order_by(FiscalPeriod.start_date)
            .limit(1)
        )
        if earliest_open is not None:
            start = max(settings.history_floor, min(start, earliest_open))
        windows = {
            w.window_date: w
            for w in db.scalars(
                select(PostingIntakeWindow).where(
                    PostingIntakeWindow.tenant_id == tenant_id,
                    PostingIntakeWindow.owner == owner,
                    PostingIntakeWindow.window_date >= start,
                )
            )
        }
        stale_before = now - timedelta(days=settings.rescan_days)
        missing: list[date] = []
        unreconciled: list[date] = []
        old: list[date] = []
        day = start
        while day <= today:
            settled = (
                day_bounds(day)[1] + timedelta(seconds=settings.settle_seconds) <= now
            )
            window = windows.get(day)
            if settled:
                if window is None:
                    missing.append(day)
                elif window.state != "reconciled":
                    unreconciled.append(day)
                elif (
                    window.last_checked_at is None
                    or aware(window.last_checked_at) < stale_before
                ):
                    old.append(day)
            day += timedelta(days=1)
        for day in [*missing, *unreconciled, *old]:
            if pulled >= settings.rescan_batch:
                break
            pulled += 1
            try:
                value = source(db, scope, window_date=day)
                if value is None:
                    continue
                summary = coerce_window_summary(value, expected_day=day)
            except SummaryInvalid as exc:
                emit(
                    runtime.health,
                    PostingObservation(
                        code=ObservationCode.SUMMARY_INVALID,
                        severity=ObservationSeverity.CRITICAL,
                        tenant_id=tenant_id,
                        owner=owner,
                        key=f"summary_invalid:window:{owner}:{day.isoformat()}",
                        detail={"code": exc.code},
                    ),
                )
                continue
            reconcile_window(
                db,
                tenant_id=tenant_id,
                owner=owner,
                summary=summary,
                settle_seconds=settings.settle_seconds,
                history_floor=settings.history_floor,
                now=now,
                health=runtime.health,
            )
            done += 1
    return done


def retry_waiting_job(session: Session, scope: Any, run_context: Any) -> Any:
    resolved = retry_due(session, scope, _runtime())
    return _outcome(run_context, f"resolved {resolved}", {"resolved": resolved})


def rescan_windows_job(session: Session, scope: Any, run_context: Any) -> Any:
    reconciled = rescan_windows(session, scope, _runtime())
    return _outcome(run_context, f"summarised {reconciled}", {"summarised": reconciled})


POSTING_JOBS: Final[tuple[JobSpec, ...]] = (
    JobSpec(
        code="posting_intake.retry",
        handler="dotmac_accounting.posting_jobs:retry_waiting_job",
        plane="tenant",
        interval_seconds=60,
        description="Re-evaluate waiting posting-intake rows; raise stale alerts.",
    ),
    JobSpec(
        code="posting_intake.rescan_windows",
        handler="dotmac_accounting.posting_jobs:rescan_windows_job",
        plane="tenant",
        interval_seconds=300,
        description="Pull and reconcile producer UTC-day summaries in rolling batches.",
    ),
)

__all__ = [
    "POSTING_JOBS",
    "PostingRuntimeNotBound",
    "bind_posting_runtime",
    "rescan_windows",
    "retry_waiting_job",
    "rescan_windows_job",
    "unbind_posting_runtime",
]
