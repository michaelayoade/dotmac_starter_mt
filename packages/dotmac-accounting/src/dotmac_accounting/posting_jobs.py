"""JobSpecs and handlers of the posting intake (GAP-7 A2).

Two tenant-plane jobs, both ``concurrency='single'`` (the kernel contract), both
idempotent and safe to redeliver:

* ``posting_intake.retry``: re-evaluates waiting rows (and unreconciled opening
  seals) every minute, in partition and sequence order, and raises stale-waiting
  observations. Rows heal themselves; there is no staff queue.
* ``posting_intake.rescan_windows``: pulls producer UTC-day summaries through the
  per-owner ``WindowSummarySource`` (T1) in rolling batches
  (``rescan_batch``, shared across owners), round-robin over the newest missing
  days, the oldest unreconciled days and the oldest days not checked within
  ``rescan_days`` (newer than ``resummarize_days``). Across
  deployments (T2) summaries are pushed to ``reconcile_window`` instead and this
  job finds nothing to pull.

Handlers read the assembly runtime bound by ``bind_posting_runtime`` at startup;
an unbound runtime fails the job loudly (dead-letter) only when the intake is in
use. An assembly that composes accounting without adopting the intake, or a
tenant that never used it, gets an OK no-op outcome (``intake_not_adopted`` /
``intake_not_in_use``), never a dead-letter loop.

The handler contract is ``handler(session, scope, run_context) -> JobOutcome``
and ``JobOutcome`` belongs to the runner package, which a module never imports
(ADR-0006 s2). The handler therefore builds the outcome from the class that
defines the ``run_context`` the runner handed it.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from itertools import zip_longest
from typing import Any, Final

from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.transactions import conflict_savepoint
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
)
from dotmac_accounting.posting_windows import (
    aware,
    day_bounds,
    intake_owners,
    reconcile_window,
    settings_adopted,
)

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


class JobOutcomeUnavailable(RuntimeError):
    """The run context's module does not define ``JobOutcome``."""


def _outcome(run_context: Any, detail: str, counters: dict[str, int]) -> Any:
    runner_module = sys.modules.get(type(run_context).__module__)
    outcome = getattr(runner_module, "JobOutcome", None)
    if outcome is None:
        raise JobOutcomeUnavailable(type(run_context).__module__)
    return outcome(detail=detail, counters=counters)


def rescan_windows(db: Session, scope: Any, runtime: PostingRuntime) -> int:
    """Pull and reconcile up to ``rescan_batch`` producer day-summaries, shared
    fairly across owners. Each day is pulled in its own savepoint, so a failing
    port or one bad value never stalls the others (R2 F1). Candidates are taken
    round-robin from three lists (newest missing days, oldest unreconciled days,
    oldest stale days), so days the producer cannot yet summarise never starve
    the rest (R2 F8)."""
    ctx = make_ctx(db, scope, runtime)
    settings, now = ctx.settings, ctx.now
    tenant_id = ctx.tenant_id
    owners = [o for o in sorted(runtime.window_sources) if ctx.is_enabled(o)]
    if not owners:
        return 0
    quota = max(1, settings.rescan_batch // len(owners))
    done = 0
    for owner in owners:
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
                elif window.last_checked_at is None or (
                    aware(window.last_checked_at) < stale_before
                ):
                    old.append(day)
            day += timedelta(days=1)
        candidates = [
            d
            for group in zip_longest(reversed(missing), unreconciled, old)
            for d in group
            if d is not None
        ]
        for day in candidates[:quota]:
            try:
                with conflict_savepoint(db):
                    value = source(db, scope, window_date=day)
                    if value is None:
                        continue
                    summary = coerce_window_summary(value, expected_day=day)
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
            except Exception as exc:
                emit(
                    runtime.health,
                    PostingObservation(
                        code=ObservationCode.ROW_ERROR,
                        severity=ObservationSeverity.CRITICAL,
                        tenant_id=tenant_id,
                        owner=owner,
                        key=f"row_error:window:{owner}:{day.isoformat()}",
                        detail={"exception": type(exc).__name__},
                    ),
                )
    return done


def _idle_reason(session: Session, scope: Any) -> str | None:
    """Why a job has nothing to do: an assembly that composes accounting without
    adopting the intake, or a tenant that never used it, must see an OK no-op and
    never a dead-letter loop (R2 F7)."""
    if not settings_adopted():
        return "intake_not_adopted"
    if not intake_owners(session, scope.tenant_id):
        return "intake_not_in_use"
    return None


def retry_waiting_job(session: Session, scope: Any, run_context: Any) -> Any:
    idle = _idle_reason(session, scope)
    if idle is not None:
        return _outcome(run_context, idle, {})
    resolved = retry_due(session, scope, _runtime())
    return _outcome(run_context, f"resolved {resolved}", {"resolved": resolved})


def rescan_windows_job(session: Session, scope: Any, run_context: Any) -> Any:
    idle = _idle_reason(session, scope)
    if idle is not None:
        return _outcome(run_context, idle, {})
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
    "JobOutcomeUnavailable",
    "PostingRuntimeNotBound",
    "bind_posting_runtime",
    "rescan_windows",
    "retry_waiting_job",
    "rescan_windows_job",
    "unbind_posting_runtime",
]
