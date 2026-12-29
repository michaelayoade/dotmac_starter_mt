"""The report screens (facet-relative ``staff`` surface).

Thin adapter over ``figures`` and ``exports``: no queries here. A report on
screen is described entirely by its parameters (``ref``, filters ``f.<name>``,
groups ``g1..``, totals ``t1..``, ``from``, ``to``), so a link reproduces it and
every form sends the same ones back.

``ref`` is ``report:<code>`` (declared), ``view:<id>`` (saved) or
``data:<dataset code>`` (the records of a dataset).
"""

from __future__ import annotations

import csv
import hmac
import io
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import shown_word
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.display import get_request_display
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.page_addresses import set_route_page
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import surface_path
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_reporting import emailing, exports, figures, kept, layouts
from dotmac_reporting.access import may_filter, own_columns, viewer_of
from dotmac_reporting.contracts import ColumnType
from dotmac_reporting.datasets import Dataset, Viewer, datasets_for, find_dataset
from dotmac_reporting.errors import (
    ReportingConflict,
    ReportingNotFound,
    ReportingRefused,
)
from dotmac_reporting.figures import READ, ReportShape, Total
from dotmac_reporting.words import words_for

router = APIRouter(prefix="/reports", tags=["web"])

_PKG_DIR = Path(__file__).resolve().parent
_T = "reporting/admin/reporting/"
_NUMBERS = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
_SLOTS = 3


def template_dir() -> Path:
    """This package's namespaced Jinja root, resolved by package path."""
    return _PKG_DIR / "templates"


@dataclass(frozen=True)
class _Caller:
    request: Request
    db: Session
    tenant: Tenant
    viewer: Viewer
    words: Mapping[str, str]

    @property
    def scope(self) -> TenantScope:
        return TenantScope(self.tenant.id)

    def now(self) -> datetime:
        """The time in the organisation's time zone."""
        display = get_request_display(self.request, self.db)
        return datetime.now(UTC).astimezone(display.timezone)


def _caller(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> _Caller:
    registry = getattr(request.app.state, "wording_registry", None)
    return _Caller(
        request,
        db,
        tenant,
        viewer_of(db, tenant, party),
        words_for(registry, db, tenant.id),
    )


async def _ids(request: Request) -> list[str]:
    """Records ticked on a list, sent as repeated ``ids``."""
    return [v for v in (await request.form()).getlist("ids") if isinstance(v, str)]


async def _form(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


def _label(column: object) -> str:
    name = getattr(column, "name", str(column))
    return getattr(column, "label", "") or name.replace("_", " ").capitalize()


def _href(caller: _Caller, route: str, params: Mapping[str, str]) -> str:
    query = urlencode({k: v for k, v in params.items() if v})
    return surface_path(caller.request, route) + (f"?{query}" if query else "")


# ── the list of reports ─────────────────────────────────────────────────────


@router.get("", name="list", response_model=None)
def reports_page(caller: _Caller = Depends(_caller)) -> HTMLResponse:
    w, viewer = caller.words, caller.viewer
    entries = [
        (
            f"report:{item.definition.code}",
            item.definition.label,
            w["kind_hidden" if item.hidden else "kind_report"],
        )
        for item in figures.ready_reports(caller.db, scope=caller.scope, viewer=viewer)
    ]
    entries += [
        (
            view.ref,
            view.name,
            f"{w['kind_view']}, {w['owner_left']}" if view.left else w["kind_view"],
        )
        for view in figures.saved_views(caller.db, scope=caller.scope, viewer=viewer)
    ]
    entries += [
        (f"data:{item.code}", item.label, w["kind_data"])
        for item in datasets_for(viewer)
    ]
    closed = figures.closed_periods(caller.db, scope=caller.scope, viewer=viewer)
    return render(
        caller.request,
        _T + "list.html",
        {
            "words": w,
            "entries": [
                {
                    "label": label,
                    "kind": kind,
                    "href": _href(caller, "report", {"ref": ref}),
                }
                for ref, label, kind in entries
            ],
            "closed": [
                {
                    "label": item.title,
                    "start": item.figures.period_start,
                    "end": item.figures.period_end,
                    "closed_at": item.figures.closed_at,
                    "href": _href(
                        caller,
                        "report",
                        {
                            "ref": item.ref,
                            "from": str(item.figures.period_start),
                            "to": str(item.figures.period_end),
                        },
                    ),
                }
                for item in closed
            ],
            "exports_url": surface_path(caller.request, "exports"),
            "dashboards_url": surface_path(caller.request, "dashboards"),
            "files_url": surface_path(caller.request, "files")
            if layouts.offered(caller.db, scope=caller.scope, viewer=viewer)
            else "",
        },
    )


# ── one report ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _Asked:
    ref: str
    title: str
    dataset: Dataset
    #: The shape of the declared report or saved view.
    stored: ReportShape
    shape: ReportShape
    view: figures.SavedViewInfo | None
    period: tuple[date, date] | None
    period_error: str | None

    @property
    def changed(self) -> bool:
        return (
            dict(self.shape.filters) != dict(self.stored.filters)
            or self.shape.group_by != self.stored.group_by
            or self.shape.totals != self.stored.totals
            or self.shape.columns != self.stored.columns
        )


def _period(
    caller: _Caller, params: Mapping[str, str]
) -> tuple[tuple[date, date] | None, str | None]:
    start, end = params.get("from", ""), params.get("to", "")
    if not start and not end:
        return None, None
    try:
        return (date.fromisoformat(start), date.fromisoformat(end)), None
    except ValueError:
        return None, caller.words["period_needs_both"]


#: Set by ``sending`` in an application with notices; None: nothing is scheduled.
_scheduler: Callable[..., None] | None = None


def use_sender(scheduler: Callable[..., None] | None) -> None:
    global _scheduler
    _scheduler = scheduler


def _shape(params: Mapping[str, str], stored: ReportShape) -> ReportShape:
    """The shape the parameters describe; the stored one if they describe none."""
    if "shaped" not in params:
        return stored
    groups = [params[f"g{i}"] for i in range(1, 6) if params.get(f"g{i}")]
    totals = []
    for i in range(1, 21):
        operation, _, column = params.get(f"t{i}", "").partition(":")
        if column:
            totals.append(Total(column, operation))
    filters = {
        key.removeprefix("f."): value
        for key, value in params.items()
        if key.startswith("f.") and value
    }
    return ReportShape(
        stored.dataset,
        filters,
        tuple(dict.fromkeys(groups)),
        tuple(dict.fromkeys(totals)),
        tuple(
            dict.fromkeys(params[f"c{i}"] for i in range(1, 13) if params.get(f"c{i}"))
        ),
        stored.by_date,
        stored.apart,
        stored.apart_beside,
    )


def _asked(caller: _Caller, params: Mapping[str, str]) -> _Asked:
    ref, viewer = params.get("ref", ""), caller.viewer
    kind, _, key = ref.partition(":")
    title, stored, view = None, None, None
    if kind == "report":
        for item in figures.ready_reports(caller.db, scope=caller.scope, viewer=viewer):
            if item.definition.code == key:
                title, stored = item.definition.label, item.definition.shape
    elif kind == "view":
        for item in figures.saved_views(caller.db, scope=caller.scope, viewer=viewer):
            if item.ref == ref:
                title, stored, view = item.name, item.shape, item
    elif kind == "data":
        stored = ReportShape(key)
    dataset = None
    if stored is not None:
        dataset = find_dataset(stored.dataset, caller.viewer)
    if stored is None or dataset is None or not viewer.holds(dataset.permission):
        raise ReportingNotFound("no report of that name is available to you")
    period, period_error = _period(caller, params)
    return _Asked(
        ref,
        title or dataset.label,
        dataset,
        stored,
        _shape(params, stored),
        view,
        period,
        period_error,
    )


def _own(asked: _Asked, viewer: Viewer) -> figures.SavedViewInfo | None:
    """The saved view on screen, if it is this person's to change."""
    view = asked.view
    return view if view is not None and view.owner_id == viewer.person_id else None


def _carried(params: Mapping[str, str]) -> dict[str, str]:
    """The parameters that describe the report on screen."""
    return {
        key: value
        for key, value in params.items()
        if value
        and (
            key in ("ref", "shaped", "from", "to", "copy")
            or key.startswith("f.")
            or (key[:1] in "gtc" and key[1:].isdigit())
        )
    }


def _unavailable(caller: _Caller) -> HTMLResponse:
    return render(
        caller.request,
        _T + "unavailable.html",
        {"words": caller.words, "back_url": surface_path(caller.request, "list")},
        status_code=404,
    )


def _table(
    caller: _Caller,
    dataset: Dataset,
    columns: tuple[str, ...],
    rows: tuple[tuple[str, ...], ...],
) -> dict[str, Any]:
    w = caller.words
    labels = {column.name: _label(column) for column in dataset.columns}
    drawn = []
    for name in columns:
        operation, _, column = name.partition("_")
        if name == "count":
            drawn.append({"key": name, "label": w["count"], "align": "end"})
        elif name in labels:
            drawn.append({"key": name, "label": labels[name]})
        elif operation in ("sum", "min", "max") and column in labels:
            label = f"{w[operation]} {labels[column].lower()}"
            drawn.append({"key": name, "label": label, "align": "end"})
        else:
            drawn.append({"key": name, "label": name})
    return {"columns": drawn, "rows": _worded(dataset, columns, rows)}


def _worded(
    dataset: Dataset, columns: tuple[str, ...], rows: tuple[tuple[str, ...], ...]
) -> tuple[tuple[str, ...], ...]:
    """Choice and yes/no cells as the field's words; other text as it is."""
    words: dict[str, dict[str, str]] = {}
    for column in dataset.columns:
        if column.type == ColumnType.CHOICE:
            words[column.name] = {v: w.default for v, w in column.choices}
        elif column.type == ColumnType.BOOLEAN:
            yes = str(shown_word(column, True))
            no = str(shown_word(column, False))
            words[column.name] = {"True": yes, "true": yes, "False": no, "false": no}
    return tuple(
        tuple(
            words.get(name, {}).get(value, value)
            for name, value in zip(columns, row, strict=False)
        )
        for row in rows
    )


def _controls(caller: _Caller, dataset: Dataset, shape: ReportShape) -> dict[str, Any]:
    w = caller.words
    seen = own_columns(dataset, caller.viewer).values()
    groups = [(column.name, _label(column)) for column in seen]
    totals = [
        (f"{operation}:{column.name}", f"{w[operation]} {_label(column).lower()}")
        for column in seen
        if column.type in _NUMBERS
        for operation in ("sum", "min", "max")
    ]
    chosen_totals = [f"{t.operation}:{t.column}" for t in shape.totals]
    return {
        "columns": [
            {
                "name": f"c{i + 1}",
                "label": f"{w['chosen_column']} {i + 1}",
                "value": shape.columns[i] if i < len(shape.columns) else "",
                "options": groups,
            }
            for i in range(min(12, max(6, len(shape.columns) + 1)))
        ],
        "filters": [
            {
                "name": f"f.{item.name}",
                "label": _label(item),
                "value": shape.filters.get(item.name, ""),
                "kind": "number" if item.type == ColumnType.INTEGER else "text",
            }
            for item in dataset.filters
            if may_filter(dataset, caller.viewer, item.name)
        ],
        "groups": [
            {
                "name": f"g{i + 1}",
                "label": w["group_by"] if i == 0 else f"{w['then_by']} ({i + 1})",
                "value": shape.group_by[i] if i < len(shape.group_by) else "",
                "options": groups,
            }
            for i in range(max(_SLOTS, len(shape.group_by)))
        ],
        "totals": [
            {
                "name": f"t{i + 1}",
                "label": f"{w['total']} {i + 1}",
                "value": chosen_totals[i] if i < len(chosen_totals) else "",
                "options": totals,
            }
            for i in range(max(_SLOTS, len(chosen_totals)) if totals else 0)
        ],
    }


def _report_page(
    caller: _Caller, params: Mapping[str, str], error: str | None = None
) -> HTMLResponse:
    w, viewer, db, scope = caller.words, caller.viewer, caller.db, caller.scope
    ref = params.get("ref", "")
    period, _ = _period(caller, params)
    stored_close = None
    copies: tuple[figures.ClosedPeriod, ...] = ()
    if period is not None and "shaped" not in params:
        copies = figures.copies(
            db,
            scope=scope,
            viewer=viewer,
            ref=ref,
            period_start=period[0],
            period_end=period[1],
        )
        asked_copy = params.get("copy", "")
        stored_close = next(
            (item for item in copies if str(item.number) == asked_copy),
            copies[-1] if copies else None,
        )
    context: dict[str, object] = {
        "words": w,
        "back_url": surface_path(caller.request, "list"),
    }
    if stored_close is not None:
        # Stored figures stand on their own: the view may since have changed.
        dataset = find_dataset(stored_close.dataset_code, viewer)
        assert dataset is not None  # closed_period checked it
        shape, result, title = (
            stored_close.shape,
            stored_close.figures,
            stored_close.title,
        )
        labels = {item.name: _label(item) for item in dataset.filters}
        context["closed_filters"] = [
            {"label": labels.get(name, name), "value": value}
            for name, value in shape.filters.items()
        ]
        context.update(_copy(caller, ref, stored_close, copies, dataset))
        carried = _carried(params) | {"copy": str(stored_close.number)}
        days = (stored_close.figures.period_start, stored_close.figures.period_end)
        context.update(
            {
                "keep_places": kept.places(db, scope.tenant_id, viewer, *days)
                if None not in days and kept.may_keep(viewer, ref, dataset, shape)
                else (),
                "keep_url": surface_path(caller.request, "keep"),
                "kept_on": params.get("kept", ""),
                "carried": carried,
                "email_url": surface_path(caller.request, "email"),
                "figures_url": surface_path(caller.request, "figures_file")
                if viewer.holds(dataset.export_permission or "")
                else "",
                "sent_to": params.get("sent", ""),
                "sent_before": params.get("sent_before", ""),
            }
        )
    else:
        try:
            asked = _asked(caller, params)
        except ReportingNotFound:
            return _unavailable(caller)
        dataset, shape, title = asked.dataset, asked.shape, asked.title
        error = error or asked.period_error
        result = None
        try:
            result = figures.run_report(
                db,
                scope=scope,
                viewer=viewer,
                shape=shape,
                now=caller.now(),
                period=asked.period,
            )
        except (ReportingRefused, DomainError) as refused:
            error = error or str(refused)
        carried = _carried(params)
        latest = next(
            (
                item
                for item in exports.my_exports(db, scope=scope, viewer=viewer)
                if item.dataset_code == dataset.code
            ),
            None,
        )
        own_view = _own(asked, viewer)
        ready = None
        if asked.ref.startswith("report:") and viewer.holds(figures.CHANGE_READY):
            ready = next(
                (
                    item
                    for item in figures.ready_reports(db, scope=scope, viewer=viewer)
                    if f"report:{item.definition.code}" == asked.ref
                ),
                None,
            )
        context.update(
            {
                "carried": carried,
                "report_url": surface_path(caller.request, "report"),
                "controls": _controls(caller, dataset, shape),
                "dated": dataset.dated or bool(figures.cut_by(dataset, shape)),
                "from_value": params.get("from", ""),
                "to_value": params.get("to", ""),
                "save_url": surface_path(caller.request, "save_view"),
                "view_name": own_view.name if own_view else "",
                "view_shared": bool(own_view and own_view.shared),
                "view_roles": ", ".join(own_view.shared_roles) if own_view else "",
                "view_dashboard": own_view.dashboard if own_view else "",
                "schedule_url": surface_path(caller.request, "schedule_view")
                if own_view and _scheduler is not None
                else "",
                "may_share": viewer.holds(figures.SHARE),
                "ready": ready,
                "ready_url": surface_path(caller.request, "ready_report")
                if ready
                else "",
                "delete_url": surface_path(caller.request, "delete_view")
                if own_view
                or (asked.view and asked.view.left and viewer.holds(figures.SHARE))
                else "",
                "close_url": surface_path(caller.request, "close")
                if asked.period is not None
                and result is not None
                and asked.ref.partition(":")[0] != "data"
                and not asked.changed
                and figures.may_close(viewer, dataset, shape)
                else "",
                "export_url": surface_path(caller.request, "export")
                if viewer.holds(dataset.export_permission or "")
                else "",
                "latest": _export_row(caller, latest) if latest else None,
                "refresh_url": _href(caller, "report", carried),
                "exports_url": surface_path(caller.request, "exports"),
                "figures_url": surface_path(caller.request, "figures_file")
                if result is not None and viewer.holds(dataset.export_permission or "")
                else "",
                "email_url": surface_path(caller.request, "email")
                if result is not None
                else "",
                "sent_to": params.get("sent", ""),
                "sent_before": params.get("sent_before", ""),
                "keep_places": kept.places(db, scope.tenant_id, viewer, *asked.period)
                if result is not None
                and asked.period is not None
                and not asked.changed
                and kept.may_keep(viewer, asked.ref, dataset, shape)
                else (),
                "keep_url": surface_path(caller.request, "keep"),
                "kept_on": params.get("kept", ""),
            }
        )
    context.update(
        {
            "title": title,
            "error": error,
            "result": result,
            "past": bool(
                result and result.period_end and result.period_end < caller.now().date()
            ),
            "table": _table(caller, dataset, result.columns, result.rows)
            if result
            else None,
            "totals": _table(caller, dataset, result.total_columns, result.totals)
            if result
            else None,
        }
    )
    return render(caller.request, _T + "report.html", context)


@router.get("/report", name="report", response_model=None)
def report_page(request: Request, caller: _Caller = Depends(_caller)) -> HTMLResponse:
    return _report_page(caller, dict(request.query_params))


# ── saved views ─────────────────────────────────────────────────────────────


@router.post("/views", name="save_view", response_model=None)
def view_save(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    try:
        asked = _asked(caller, form)
        own = _own(asked, caller.viewer)
        with caller.db.begin_nested():
            saved = figures.save_view(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                name=form.get("name", ""),
                shape=asked.shape,
                shared=form.get("shared") == "true",
                shared_roles=form.get("shared_roles", "").split(","),
                dashboard=form.get("dashboard", ""),
                view_id=own.id if own else None,
            )
    except ReportingNotFound:
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, form, str(refused))
    params = {"ref": saved.ref}
    params.update({k: form[k] for k in ("from", "to") if form.get(k)})
    return RedirectResponse(_href(caller, "report", params), status_code=303)


@router.post("/views/delete", name="delete_view", response_model=None)
def view_delete(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    try:
        view_id = UUID(form.get("ref", "").removeprefix("view:"))
        figures.delete_view(
            caller.db, scope=caller.scope, viewer=caller.viewer, view_id=view_id
        )
    except (ValueError, ReportingNotFound):
        return _unavailable(caller)
    return RedirectResponse(surface_path(caller.request, "list"), status_code=303)


@router.post("/ready", name="ready_report", response_model=None)
def ready_report(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    """Keep what is on screen for everyone, hide, show, or put back."""
    ref, do = form.get("ref", ""), form.get("do", "")
    code = ref.removeprefix("report:")
    who = {"scope": caller.scope, "viewer": caller.viewer, "code": code}
    try:
        with caller.db.begin_nested():
            if do in ("hide", "show"):
                figures.hide_ready(caller.db, hidden=do == "hide", **who)
            elif do == "restore":
                figures.restore_ready(caller.db, **who)
            elif do == "keep":
                figures.change_ready(
                    caller.db,
                    name=form.get("name", ""),
                    shape=_asked(caller, form).shape,
                    dashboard=form.get("dashboard", ""),
                    **who,
                )
            else:
                return _unavailable(caller)
    except ReportingNotFound:
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, form, str(refused))
    return RedirectResponse(_href(caller, "report", {"ref": ref}), status_code=303)


@router.post("/views/schedule", name="schedule_view", response_model=None)
def view_schedule(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    """Tell the roles named, and oneself if ticked, on a day. Both empty stops."""
    if _scheduler is None:
        return _unavailable(caller)
    ref = form.get("ref", "")
    try:
        with caller.db.begin_nested():
            _scheduler(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                view_id=UUID(ref.removeprefix("view:")),
                cadence=form.get("cadence", ""),
                day=int(form.get("day") or 0),
                people=[caller.viewer.person_id] if form.get("me") == "true" else [],
                roles=[r.strip() for r in form.get("roles", "").split(",") if r],
                today=caller.now().date(),
            )
    except (ValueError, ReportingNotFound):
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, {"ref": ref}, str(refused))
    return RedirectResponse(_href(caller, "report", {"ref": ref}), status_code=303)


# ── dashboards ──────────────────────────────────────────────────────────────

_ON_ONE_PAGE = 24


@router.get("/dashboards", name="dashboards", response_model=None)
def dashboards_page(caller: _Caller = Depends(_caller)) -> HTMLResponse:
    """Saved reports by the dashboard they are on, each worked out now as the
    person looking."""
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    views = sorted(
        (
            view
            for view in figures.saved_views(db, scope=scope, viewer=viewer)
            if view.dashboard
        ),
        key=lambda view: (view.dashboard, view.name),
    )
    ready = [
        item.definition
        for item in figures.ready_reports(db, scope=scope, viewer=viewer)
        if item.definition.dashboard and not item.hidden
    ]
    drawn = [
        (item.dashboard, item.label, f"report:{item.code}", item.shape)
        for item in ready
    ] + [(view.dashboard, view.name, view.ref, view.shape) for view in views]
    boards: dict[str, list[dict[str, object]]] = {}
    for board, name, ref, shape in sorted(drawn, key=lambda d: d[:2])[:_ON_ONE_PAGE]:
        dataset = find_dataset(shape.dataset, viewer)
        assert dataset is not None  # ready_reports and saved_views checked it
        part: dict[str, object] = {
            "name": name,
            "href": _href(caller, "report", {"ref": ref}),
        }
        try:
            result = figures.run_report(
                db, scope=scope, viewer=viewer, shape=shape, now=caller.now()
            )
        except ReportingRefused as refused:
            part["error"] = str(refused)
        else:
            part["count"] = result.record_count
            part["totals"] = _table(
                caller, dataset, result.total_columns, result.totals
            )
        boards.setdefault(board, []).append(part)
    return render(
        caller.request,
        _T + "dashboards.html",
        {
            "words": caller.words,
            "boards": boards,
            "back_url": surface_path(caller.request, "list"),
        },
    )


# ── closing a period ────────────────────────────────────────────────────────


@router.post("/close", name="close", response_model=None)
def period_close(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    period, _ = _period(caller, form)
    if period is None:
        return _report_page(caller, form, caller.words["period_needs_both"])
    if form.get("confirmed") != "true":
        return _report_page(caller, form, caller.words["confirm_needed"])
    try:
        with caller.db.begin_nested():
            figures.close_period(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                ref=form.get("ref", ""),
                period_start=period[0],
                period_end=period[1],
                now=caller.now(),
                again=form.get("again") == "true",
            )
    except ReportingNotFound:
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, form, str(refused))
    params = {k: form[k] for k in ("ref", "from", "to")}
    return RedirectResponse(_href(caller, "report", params), status_code=303)


def _copy(
    caller: _Caller,
    ref: str,
    shown: figures.ClosedPeriod,
    kept: tuple[figures.ClosedPeriod, ...],
    dataset: Dataset,
) -> dict[str, object]:
    """What stands beside a kept copy: its number, who, and what can be done."""
    w, viewer, db = caller.words, caller.viewer, caller.db
    assert shown.id is not None and shown.made_by is not None
    signed = figures.signature(db, scope=caller.scope, close_id=shown.id)
    people = [shown.made_by] + ([signed.signed_by] if signed else [])
    names = figures.person_names(db, scope=caller.scope, ids=people)
    facts = [
        {"label": w["copy"], "value": f"{shown.number} / {kept[-1].number}"},
        {"label": w["made_by"], "value": names.get(shown.made_by, "")},
        {
            "label": w["signed_by"],
            "value": names.get(signed.signed_by, "") if signed else w["not_signed"],
        },
    ]
    if figures.reopened_since(db, scope=caller.scope, kept=shown) is not None:
        facts.append({"label": w["month"], "value": w["month_reopened"]})
    period = (shown.figures.period_start, shown.figures.period_end)
    query = {"ref": ref, "from": str(period[0]), "to": str(period[1])}
    before = [item for item in kept if item.number < shown.number]
    changed = figures.differences(before[-1].figures, shown.figures) if before else ()
    again = (
        viewer.holds(figures.CLOSE)
        and dataset.sees_all is not None
        and viewer.holds(dataset.sees_all)
    )
    return {
        "copy_facts": facts,
        "copy_links": [
            {
                "label": f"{w['copy']} {item.number}",
                "href": _href(caller, "report", query | {"copy": str(item.number)}),
            }
            for item in kept
            if item.number != shown.number
        ],
        "sign_url": surface_path(caller.request, "sign")
        if signed is None and viewer.holds(figures.SIGN)
        else "",
        "close_id": str(shown.id),
        "file_links": [
            {
                "label": f"{w['make_file']}: {item.name}",
                "href": _href(
                    caller,
                    "file_form",
                    {"code": item.code, "copy": str(shown.id), "data": dataset.code},
                ),
            }
            for item in layouts.offered(db, scope=caller.scope, viewer=viewer)
            if dataset in layouts.sources_of(item.data, viewer)
        ]
        if signed
        else [],
        "again_url": surface_path(caller.request, "close") if again else "",
        "copy_query": query,
        "download_url": _href(caller, "copy_file", {"copy_id": str(shown.id)})
        if viewer.holds(dataset.export_permission or "")
        else "",
        "differences": _table(
            caller, dataset, shown.figures.columns, [line[1:] for line in changed]
        )
        if changed
        else None,
        "marks": [line[0] for line in changed],
    }


@router.post("/sign", name="sign", response_model=None)
def period_sign(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    try:
        with caller.db.begin_nested():
            figures.sign_period(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                close_id=UUID(form.get("close_id", "")),
                now=caller.now(),
            )
    except (ValueError, ReportingNotFound):
        return _unavailable(caller)
    except (ReportingRefused, ReportingConflict) as refused:
        return _report_page(caller, form, str(refused))
    params = {k: form.get(k, "") for k in ("ref", "from", "to")}
    return RedirectResponse(_href(caller, "report", params), status_code=303)


@router.get("/copy", name="copy_file", response_model=None)
def copy_file(copy_id: UUID, caller: _Caller = Depends(_caller)) -> Response:
    """The kept figures themselves, not a new run."""
    found = next(
        (
            item
            for item in figures.closed_periods(
                caller.db, scope=caller.scope, viewer=caller.viewer, limit=10_000
            )
            if item.id == copy_id
        ),
        None,
    )
    dataset = None if found is None else find_dataset(found.dataset_code, caller.viewer)
    if (
        found is None
        or dataset is None
        or not caller.viewer.holds(dataset.export_permission or "")
    ):
        return _unavailable(caller)
    name = f"copy-{found.number}-{found.figures.period_end}.csv"
    return _csv(_csv_of(caller, dataset, found.figures), name)


def _safe(value: object) -> str:
    """Text a spreadsheet would read as a formula is written as text."""
    said = str(value)
    if said[:1] in ("=", "+", "-", "@", "\t", "\r") and not _number(said):
        return "'" + said
    return said


def _number(said: str) -> bool:
    try:
        Decimal(said.replace(",", ""))
    except InvalidOperation:
        return False
    return True


def _csv_of(caller: _Caller, dataset: Dataset, result: figures.Figures) -> bytes:
    """The figures as they are on screen: the lines, then the totals."""
    out = io.StringIO()
    writer = csv.writer(out)
    parts = [(result.columns, result.rows)]
    if result.totals:
        parts.append((result.total_columns, result.totals))
    for number, (columns, rows) in enumerate(parts):
        table = _table(caller, dataset, columns, rows)
        if number:
            writer.writerow([])
        writer.writerow([_safe(column["label"]) for column in table["columns"]])
        writer.writerows([_safe(cell) for cell in row] for row in table["rows"])
    return out.getvalue().encode("utf-8")


def _csv(content: bytes, name: str) -> Response:
    return Response(
        content,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# ── download and e-mail: the same for every report and saved view ───────────


@dataclass(frozen=True)
class _Shown:
    ref: str
    title: str
    dataset: Dataset
    shape: ReportShape
    result: figures.Figures


def _shown(caller: _Caller, params: Mapping[str, str]) -> _Shown:
    """What the report page shows for these parameters."""
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    ref = params.get("ref", "")
    period, _ = _period(caller, params)
    if period is not None and "shaped" not in params:
        kept = figures.copies(
            db,
            scope=scope,
            viewer=viewer,
            ref=ref,
            period_start=period[0],
            period_end=period[1],
        )
        if kept:
            number = params.get("copy", "")
            found = next((c for c in kept if str(c.number) == number), kept[-1])
            data = find_dataset(found.dataset_code, viewer)
            if data is None:
                raise ReportingNotFound("no report of that name is available to you")
            return _Shown(ref, found.title, data, found.shape, found.figures)
    asked = _asked(caller, params)
    if asked.period_error:
        raise ReportingRefused(asked.period_error)
    result = figures.run_report(
        db,
        scope=scope,
        viewer=viewer,
        shape=asked.shape,
        now=caller.now(),
        period=asked.period,
    )
    return _Shown(ref, asked.title, asked.dataset, asked.shape, result)


def _keep(caller: _Caller, shown: _Shown) -> exports.ExportView:
    shape, result = shown.shape, shown.result
    days = (result.period_start, result.period_end)
    today = caller.now().date()
    asked = None if None in days else days
    filters, _, _ = figures.on_dates(shown.dataset, shape, asked, today)
    return exports.keep_figures(
        caller.db,
        scope=caller.scope,
        viewer=caller.viewer,
        dataset_code=shown.dataset.code,
        columns=(
            *shape.columns,
            *shape.group_by,
            *(total.column for total in shape.totals),
        ),
        filters=filters,
        period=days,
        content=_csv_of(caller, shown.dataset, result),
        lines=len(result.rows),
        now=caller.now().astimezone(UTC),
    )


@router.post("/figures", name="figures_file", response_model=None)
def figures_file(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    """Download the figures on screen."""
    try:
        with caller.db.begin_nested():
            shown = _shown(caller, form)
            item = _keep(caller, shown)
            target = exports.open_export(
                caller.db,
                scope=caller.scope,
                viewer=caller.viewer,
                export_id=item.id,
                now=caller.now().astimezone(UTC),
            )
    except (ReportingNotFound, ValueError):
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, form, str(refused))
    # The record of the download is kept before the bytes are read.
    caller.db.commit()
    stored = exports.read_export(scope=caller.scope, target=target)
    return _csv(stored.content, item.file_name)


@router.post("/keep", name="keep", response_model=None)
def keep_report(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    """Keep the figures on screen on the record of their period."""
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    carried = _carried(form)
    try:
        # the report as its owner delivers it: nothing narrowed or reshaped
        if _asked(caller, carried).changed:
            return _report_page(caller, carried, caller.words["keep_as_delivered"])
        with db.begin_nested():
            shown = _shown(caller, carried)
            days = (shown.result.period_start, shown.result.period_end)
            if None in days or not kept.may_keep(
                viewer, shown.ref, shown.dataset, shown.shape
            ):
                return _unavailable(caller)
            place = next(
                (
                    found
                    for found in kept.places(db, scope.tenant_id, viewer, *days)
                    if (found[0], str(found[1]))
                    == (form.get("record_kind"), form.get("record_id"))
                ),
                None,
            )
            if place is None:
                return _unavailable(caller)
            kept.keep(
                db,
                scope.tenant_id,
                viewer,
                place=place,
                content=_csv_of(caller, shown.dataset, shown.result),
                title=f"{shown.title} {days[0]} to {days[1]}",
                now=caller.now().astimezone(UTC),
            )
    except (ReportingNotFound, ValueError):
        return _unavailable(caller)
    except (ReportingRefused, DomainError) as refused:
        return _report_page(caller, carried, str(refused))
    return RedirectResponse(
        _href(caller, "report", {**carried, "kept": place[2]}), status_code=303
    )


@router.post("/email", name="email", response_model=None)
def email_report(
    form: dict[str, str] = Depends(_form), caller: _Caller = Depends(_caller)
) -> Response:
    """A colleague gets a link. For anybody else the file is made and shown
    first, and goes when the person confirms it."""
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    carried = _carried(form)
    try:
        # not "to": that is the last day of the period
        address = emailing.address_of(form.get("send_to", ""))
        with db.begin_nested():
            colleague = emailing.colleague(db, scope, address)
            export_id = form.get("export_id", "")
            confirmed = bool(export_id) and hmac.compare_digest(
                form.get("seal", "").encode(),
                emailing.shown_seal(
                    scope, viewer.person_id, export_id, address
                ).encode(),
            )
            earlier = None
            if colleague is not None:
                shown = _shown(caller, form)
                earlier = emailing.send_link(
                    db,
                    scope=scope,
                    viewer=viewer,
                    to=colleague,
                    address=address,
                    ref=shown.ref,
                    dataset_code=shown.dataset.code,
                    title=shown.title,
                    path=_href(caller, "report", carried),
                    now=caller.now().astimezone(UTC),
                )
            elif confirmed:
                queued = emailing.send_file(
                    db,
                    scope=scope,
                    viewer=viewer,
                    export_id=UUID(export_id),
                    address=address,
                    now=caller.now().astimezone(UTC),
                )
                earlier = queued.earlier
            else:
                shown = _shown(caller, form)
                item = _keep(caller, shown)
                return render(
                    caller.request,
                    _T + "email_preview.html",
                    _preview(caller, carried, shown, item, address),
                )
    except (ReportingNotFound, ValueError):
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, form, str(refused))
    said = {**carried, "sent": address}
    if earlier is not None:
        said["sent_before"] = earlier.date().isoformat()
    return RedirectResponse(_href(caller, "report", said), status_code=303)


def _preview(
    caller: _Caller,
    carried: Mapping[str, str],
    shown: _Shown,
    item: exports.ExportView,
    address: str,
) -> dict[str, object]:
    w, result = caller.words, shown.result
    facts = [
        {"label": w["send_to"], "value": address},
        {"label": w["file_name"], "value": item.file_name},
        {"label": w["records"], "value": result.record_count},
    ]
    if result.period_start:
        facts.append(
            {
                "label": w["period"],
                "value": f"{result.period_start} - {result.period_end}",
            }
        )
    facts += [{"label": name, "value": value} for name, value in item.filters.items()]
    return {
        "words": w,
        "title": shown.title,
        "back_url": _href(caller, "report", carried),
        "send_url": surface_path(caller.request, "email"),
        "carried": carried,
        "send_to": address,
        "export_id": str(item.id),
        "seal": emailing.shown_seal(
            caller.scope, caller.viewer.person_id, str(item.id), address
        ),
        "facts": facts,
        "table": _table(caller, shown.dataset, result.columns, result.rows),
        "totals": _table(caller, shown.dataset, result.total_columns, result.totals)
        if result.totals
        else None,
    }


# ── exports ─────────────────────────────────────────────────────────────────


def _export_row(
    caller: _Caller,
    item: exports.ExportView,
    names: Mapping[UUID, str] | None = None,
) -> dict[str, object]:
    dataset = find_dataset(item.dataset_code, caller.viewer)
    mine = item.requested_by == caller.viewer.person_id
    downloadable = (
        mine
        and item.state == exports.ExportState.READY
        and dataset is not None
        and caller.viewer.holds(dataset.permission)
        and caller.viewer.holds(dataset.export_permission or "")
    )
    return {
        "label": dataset.label if dataset else item.dataset_code,
        "format": item.file_format.value.upper(),
        "rows": item.row_count,
        "note": item.note or "",
        "requested_at": item.requested_at,
        "expires_at": item.expires_at,
        "state": item.state.value,
        "waiting": item.state == exports.ExportState.WAITING,
        "filters": ", ".join(f"{k}: {v}" for k, v in (item.filters or {}).items()),
        "period": (item.period_start, item.period_end) if item.period_start else None,
        "by": (names or {}).get(item.requested_by, caller.words["removed_account"]),
        "download_url": surface_path(caller.request, "download", export_id=item.id)
        if downloadable
        else "",
    }


@router.post("/export", name="export", response_model=None)
def export_request(
    form: dict[str, str] = Depends(_form),
    ids: list[str] = Depends(_ids),
    caller: _Caller = Depends(_caller),
) -> Response:
    try:
        asked = _asked(caller, form)
        if asked.period_error:
            raise ReportingRefused(asked.period_error)
        filters, period, _ = figures.on_dates(
            asked.dataset, asked.shape, asked.period, caller.now().date()
        )
        exports.request_export(
            caller.db,
            scope=caller.scope,
            viewer=caller.viewer,
            dataset_code=asked.dataset.code,
            file_format=exports.ExportFormat(form.get("format", "csv")),
            now=caller.now().astimezone(UTC),
            filters=filters,
            period=period,
            ids=ids,
        )
    except ReportingNotFound:
        return _unavailable(caller)
    except ReportingRefused as refused:
        return _report_page(caller, form, str(refused))
    except ValueError:
        return _unavailable(caller)
    return RedirectResponse(surface_path(caller.request, "exports"), status_code=303)


@router.get("/exports", name="exports", response_model=None)
def exports_page(caller: _Caller = Depends(_caller)) -> HTMLResponse:
    db, scope, viewer = caller.db, caller.scope, caller.viewer
    mine = exports.my_exports(db, scope=scope, viewer=viewer)
    everyones = None
    if viewer.holds(exports.ADMINISTER):
        items = exports.all_exports(db, scope=scope, viewer=viewer)
        names = figures.person_names(
            db, scope=scope, ids=[item.requested_by for item in items]
        )
        # Another person's file is never offered here.
        everyones = [
            {**_export_row(caller, item, names), "download_url": ""} for item in items
        ]
    return render(
        caller.request,
        _T + "exports.html",
        {
            "words": caller.words,
            "rows": [_export_row(caller, item) for item in mine],
            "everyones": everyones,
            "back_url": surface_path(caller.request, "list"),
            "refresh_url": surface_path(caller.request, "exports"),
        },
    )


# A POST: taking a copy is recorded.
@router.post("/exports/{export_id}", name="download", response_model=None)
def export_download(export_id: UUID, caller: _Caller = Depends(_caller)) -> Response:
    scope = caller.scope
    try:
        target = exports.open_export(
            caller.db,
            scope=scope,
            viewer=caller.viewer,
            export_id=export_id,
            now=caller.now().astimezone(UTC),
        )
        item = next(
            row
            for row in exports.my_exports(
                caller.db, scope=scope, viewer=caller.viewer, limit=1000
            )
            if row.id == export_id
        )
    except (ReportingRefused, StopIteration):
        return _unavailable(caller)
    # The record of the download is kept before the bytes are read.
    caller.db.commit()
    stored = exports.read_export(scope=scope, target=target)
    return Response(
        content=stored.content,
        media_type=stored.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{item.file_name}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


set_route_page("reporting.report", str(router.url_path_for("report")))

__all__ = ["router", "template_dir"]
