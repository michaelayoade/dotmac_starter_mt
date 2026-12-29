"""Durable timers' facet-relative pages (contract 2), for staff and operator.

Thin adapter over ``admin.py`` and ``tasks.py``: schedules of declared jobs,
and the runs (all, waiting, failed, unknown outcome). Every command is audited
with the actor. The pages are written once: an organisation's staff see its own
jobs, the operator sees the platform's.
Templates are package data under the ``durable_timers`` namespace.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

from dotmac_kernel.audit import write_audit_event, write_platform_audit_event
from dotmac_kernel.deps import (
    authorize_party,
    get_db,
    get_platform_db,
    require_tenant,
)
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.models_platform import PlatformAdmin
from dotmac_kernel.platform_auth import require_platform_web_auth
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from dotmac_ui.tables import Tab
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_durable_timers import admin, tasks
from dotmac_durable_timers.jobs import JobCatalogue, JobEntry
from dotmac_durable_timers.planes import PLATFORM
from dotmac_durable_timers.runtime import (
    request_catalogue,
    request_platform_catalogue,
    utc_now,
)

_PKG_DIR = Path(__file__).resolve().parent
_TEMPLATES = "durable_timers/admin/durable_timers/"
_PAGE = 100
#: view -> (tab label, the statuses it shows; None for all and for unknown).
RUN_VIEWS: dict[str, tuple[str, tuple[str, ...] | None]] = {
    "all": ("Jobs", None),
    "waiting": ("Waiting", (tasks.QUEUED, tasks.WAITING)),
    "failed": ("Failed", (tasks.FAILED, tasks.REFUSED)),
    "unknown": ("Unknown outcome", None),
}


def template_dir() -> Path:
    """This package's namespaced Jinja root, resolved by package path."""
    return _PKG_DIR / "templates"


@dataclass(frozen=True, slots=True)
class _Caller:
    """Who is looking, at whose jobs, and how what they do is recorded."""

    db: Session
    #: The organisation, or ``PLATFORM`` for the operator.
    tenant_id: UUID
    actor: str
    catalogue: JobCatalogue
    #: ``record(action, entity_type, entity_id, details)``
    record: Callable[[str, str, str, dict[str, object]], None]
    #: Which pair of page templates: the staff's or the operator's.
    pages: str
    #: Whether this person holds a right; decides which buttons are drawn. Each
    #: command checks its own right again.
    may: Callable[[str], bool]


def _staff(permission: str) -> Callable[..., _Caller]:
    def caller(
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        catalogue: JobCatalogue = Depends(request_catalogue),
        party: Party = Depends(require_web_permission(permission)),
    ) -> _Caller:
        def record(
            action: str, kind: str, entity_id: str, details: dict[str, object]
        ) -> None:
            write_audit_event(
                db,
                tenant_id=tenant.id,
                actor_party_id=party.id,
                actor_type="user",
                actor_id=str(party.id),
                action=action,
                entity_type=kind,
                entity_id=entity_id,
                details=details,
            )

        def may(right: str) -> bool:
            return authorize_party(db, tenant=tenant, party=party, code=right)

        return _Caller(db, tenant.id, str(party.id), catalogue, record, "", may)

    return caller


def _operator(permission: str) -> Callable[..., _Caller]:
    """The operator sign-in is the whole guard: an operator holds no
    organisation permission, so ``permission`` is not asked for."""

    def caller(
        db: Session = Depends(get_platform_db),
        catalogue: JobCatalogue = Depends(request_platform_catalogue),
        admin_: PlatformAdmin = Depends(require_platform_web_auth),
    ) -> _Caller:
        def record(
            action: str, kind: str, entity_id: str, details: dict[str, object]
        ) -> None:
            write_platform_audit_event(
                db,
                actor_admin_id=admin_.id,
                action=action,
                entity_type=kind,
                entity_id=entity_id,
                details=details,
            )

        return _Caller(
            db,
            PLATFORM,
            str(admin_.id),
            catalogue,
            record,
            "operator_",
            lambda _right: True,
        )

    return caller


def _tabs(request: Request, who: _Caller, jobs: int, active: str) -> list[Tab]:
    counts = tasks.count_runs(who.db, tenant_id=who.tenant_id)
    runs = surface_path(request, "runs")
    tabs = [Tab("Schedules", surface_path(request, "list"), jobs, active == "")]
    for view, (label, statuses) in RUN_VIEWS.items():
        if view == "unknown":
            count = tasks.count_unknown_outcomes(who.db, tenant_id=who.tenant_id)
        else:
            count = sum(counts.get(s, 0) for s in statuses or counts)
        tabs.append(Tab(label, f"{runs}?view={view}", count, view == active))
    return tabs


def _entry(catalogue: JobCatalogue, module_code: str, job_code: str) -> JobEntry:
    entry = catalogue.get(module_code, job_code)
    if entry is None:
        raise NotFoundError("no such job")
    return entry


def _done(
    request: Request,
    who: _Caller,
    entry: JobEntry,
    action: str,
    details: dict[str, object],
) -> RedirectResponse:
    who.record(action, "job", f"{entry.module_code}:{entry.spec.code}", details)
    return RedirectResponse(surface_path(request, "list"), status_code=303)


def _run_done(
    request: Request, who: _Caller, run_id: UUID, action: str | None, view: str
) -> RedirectResponse:
    """``action`` is None when nothing changed, so there is nothing to audit."""
    if action is not None:
        who.record(action, "task_run", str(run_id), {})
    return RedirectResponse(
        f"{surface_path(request, 'runs')}?view={view}", status_code=303
    )


def _pages(guard: Callable[[str], Callable[..., _Caller]]) -> APIRouter:
    """The pages, for whoever ``guard`` lets in."""
    router = APIRouter(prefix="/jobs", tags=["web"])

    @router.get("", name="list", response_model=None)
    def jobs_index(
        request: Request,
        who: _Caller = Depends(guard("durable_timers.jobs.read")),
    ) -> HTMLResponse:
        jobs = admin.list_jobs(who.db, tenant_id=who.tenant_id, catalogue=who.catalogue)
        # Who switched a job off; an operator has no person in the organisation.
        off = [j.paused_by for j in jobs if j.paused and j.paused_by]
        names = {}
        if off and who.tenant_id != PLATFORM:
            names = {
                str(p.id): p.display_name
                for p in who.db.scalars(
                    select(Party).where(
                        Party.tenant_id == who.tenant_id,
                        Party.id.in_([UUID(v) for v in off]),
                    )
                )
            }
        return render(
            request,
            f"{_TEMPLATES}{who.pages}index.html",
            {
                "active_nav": "jobs",
                "tabs": _tabs(request, who, len(jobs), ""),
                "jobs": jobs,
                "switched_off_by": names,
                "dead_letters": admin.dead_letters(jobs),
                "may_run": who.may("durable_timers.jobs.run"),
                "may_switch": who.may("durable_timers.jobs.manage"),
                "may_schedule": who.may("durable_timers.jobs.schedule"),
            },
        )

    @router.post("/{module_code}/{job_code}/run", name="run", response_model=None)
    def job_run(
        request: Request,
        module_code: str,
        job_code: str,
        reason: str = Form("", max_length=500),
        now: datetime = Depends(utc_now),
        who: _Caller = Depends(guard("durable_timers.jobs.run")),
    ) -> RedirectResponse:
        entry = _entry(who.catalogue, module_code, job_code)
        try:
            scheduled = admin.run_now(
                who.db,
                tenant_id=who.tenant_id,
                entry=entry,
                now=now,
                reason=reason,
            )
        except ConflictError:
            # Paused: nothing changed, so nothing to audit; the page shows why.
            return RedirectResponse(surface_path(request, "list"), status_code=303)
        return _done(
            request,
            who,
            entry,
            "durable_timers.job.run_now",
            {"generation": scheduled.generation, "reason": reason.strip()},
        )

    @router.post("/{module_code}/{job_code}/pause", name="pause", response_model=None)
    def job_pause(
        request: Request,
        module_code: str,
        job_code: str,
        now: datetime = Depends(utc_now),
        who: _Caller = Depends(guard("durable_timers.jobs.manage")),
    ) -> RedirectResponse:
        entry = _entry(who.catalogue, module_code, job_code)
        try:
            changed = admin.pause(
                who.db, tenant_id=who.tenant_id, entry=entry, now=now, actor=who.actor
            )
        except ConflictError:
            # May not be switched off: nothing changed; the page says so.
            return RedirectResponse(surface_path(request, "list"), status_code=303)
        return _done(
            request,
            who,
            entry,
            "durable_timers.job.pause",
            {"changed": changed},
        )

    @router.post("/{module_code}/{job_code}/resume", name="resume", response_model=None)
    def job_resume(
        request: Request,
        module_code: str,
        job_code: str,
        now: datetime = Depends(utc_now),
        who: _Caller = Depends(guard("durable_timers.jobs.manage")),
    ) -> RedirectResponse:
        entry = _entry(who.catalogue, module_code, job_code)
        changed = admin.resume(who.db, tenant_id=who.tenant_id, entry=entry, now=now)
        return _done(
            request,
            who,
            entry,
            "durable_timers.job.resume",
            {"changed": changed},
        )

    @router.post("/{module_code}/{job_code}/schedule", name="schedule")
    def job_schedule(
        request: Request,
        module_code: str,
        job_code: str,
        interval_seconds: str = Form(""),
        cron: str = Form(""),
        seen: str = Form(..., max_length=200),
        now: datetime = Depends(utc_now),
        who: _Caller = Depends(guard("durable_timers.jobs.schedule")),
    ) -> RedirectResponse:
        entry = _entry(who.catalogue, module_code, job_code)
        seconds = interval_seconds.strip()
        # Longer than any schedule; Python refuses to read thousands of digits.
        if seconds and not (
            len(seconds) <= 12 and seconds.isascii() and seconds.isdigit()
        ):
            raise BadRequestError("the interval is a whole number of seconds")
        before, after = admin.set_schedule(
            who.db,
            tenant_id=who.tenant_id,
            entry=entry,
            now=now,
            interval_seconds=int(seconds) if seconds else None,
            cron=cron.strip() or None,
            seen=seen,
        )
        return _done(
            request,
            who,
            entry,
            "durable_timers.job.schedule_change",
            {"before": before, "after": after},
        )

    @router.post("/{module_code}/{job_code}/schedule/reset", name="schedule_reset")
    def job_schedule_reset(
        request: Request,
        module_code: str,
        job_code: str,
        seen: str = Form(..., max_length=200),
        now: datetime = Depends(utc_now),
        who: _Caller = Depends(guard("durable_timers.jobs.schedule")),
    ) -> RedirectResponse:
        entry = _entry(who.catalogue, module_code, job_code)
        before, after = admin.reset_schedule(
            who.db, tenant_id=who.tenant_id, entry=entry, now=now, seen=seen
        )
        return _done(
            request,
            who,
            entry,
            "durable_timers.job.schedule_reset",
            {"before": before, "after": after},
        )

    @router.get("/runs", name="runs", response_model=None)
    def runs_index(
        request: Request,
        view: str = "all",
        before: datetime | None = None,
        who: _Caller = Depends(guard("durable_timers.jobs.read")),
    ) -> HTMLResponse:
        if view not in RUN_VIEWS:
            raise NotFoundError("no such view")
        label, statuses = RUN_VIEWS[view]
        if view == "unknown":
            runs = tasks.list_unknown_outcomes(
                who.db, tenant_id=who.tenant_id, queued_before=before, limit=_PAGE
            )
        else:
            runs = tasks.list_runs(
                who.db,
                tenant_id=who.tenant_id,
                statuses=statuses,
                queued_before=before,
                limit=_PAGE,
            )
        older = None
        if len(runs) == _PAGE:
            query = urlencode({"view": view, "before": runs[-1].queued_at.isoformat()})
            older = f"{surface_path(request, 'runs')}?{query}"
        return render(
            request,
            f"{_TEMPLATES}{who.pages}runs.html",
            {
                "active_nav": "jobs",
                "tabs": _tabs(
                    request,
                    who,
                    len(who.catalogue.on(platform=who.tenant_id == PLATFORM)),
                    view,
                ),
                "view": view,
                "label": label,
                "runs": runs,
                "active_statuses": tasks.ACTIVE_STATUSES,
                "owner_cancelled": {
                    r.id for r in runs if tasks.cancelled_by_owner(r.kind, r.task)
                },
                "older": older,
            },
        )

    @router.post("/runs/{run_id}/cancel", name="cancel", response_model=None)
    def run_cancel(
        request: Request,
        run_id: UUID,
        who: _Caller = Depends(guard("durable_timers.jobs.manage")),
    ) -> RedirectResponse:
        try:
            outcome = tasks.cancel_run(who.db, tenant_id=who.tenant_id, run_id=run_id)
        except tasks.TaskError as exc:
            raise ConflictError(str(exc)) from None
        if outcome == tasks.CANCEL_NOT_FOUND:
            raise NotFoundError("no such run")
        changed = outcome != tasks.CANCEL_NOT_ACTIVE
        action = "durable_timers.task.cancel" if changed else None
        return _run_done(request, who, run_id, action, "all")

    @router.post("/runs/{run_id}/checked", name="checked", response_model=None)
    def run_checked(
        request: Request,
        run_id: UUID,
        who: _Caller = Depends(guard("durable_timers.jobs.manage")),
    ) -> RedirectResponse:
        changed = tasks.mark_outcome_checked(
            who.db, tenant_id=who.tenant_id, run_id=run_id, checked_by=who.actor
        )
        action = "durable_timers.task.outcome_checked" if changed else None
        return _run_done(request, who, run_id, action, "unknown")

    @router.post("/runs/{run_id}/repeat", name="repeat", response_model=None)
    def run_repeat(
        request: Request,
        run_id: UUID,
        who: _Caller = Depends(guard("durable_timers.jobs.run")),
    ) -> RedirectResponse:
        try:
            again = tasks.repeat_run(who.db, tenant_id=who.tenant_id, run_id=run_id)
        except tasks.TaskError as exc:
            raise ConflictError(str(exc)) from None
        action = "durable_timers.task.repeat" if again else None
        return _run_done(request, who, run_id, action, "failed")

    return router


router = _pages(_staff)
operator_router = _pages(_operator)


__all__ = ["RUN_VIEWS", "operator_router", "router", "template_dir"]
