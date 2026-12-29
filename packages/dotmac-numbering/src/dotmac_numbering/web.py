"""One series: what it is now, its history and the way to its actions.

The list is the framework's (`lists.py` declares it, with the format, the next
number and a waiting change as actions); a row opens this page.

The routes take a ``Side``: which scope, who is looking and what they may do. Only
the staff console has one. The kernel refuses a module page under ``/platform``,
so the platform plane has no page yet.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.display import get_request_display
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import page_date, require_web_permission
from dotmac_kernel.web_surfaces import LocalizedText, surface_path
from dotmac_ui.lists import ListDefinition, ListFieldDefinition, PageMeta
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_numbering import admin
from dotmac_numbering.formats import FormatChange
from dotmac_numbering.lists import (
    ADVANCE,
    ADVANCED,
    ANSWERED,
    CODE,
    ENTITY,
    FIELD_LABELS,
    FORMAT,
    FORMAT_CHANGED,
    PUBLISH,
    READ,
    ROUTE,
    shown_value,
)
from dotmac_numbering.models import NO_PERIOD
from dotmac_numbering.service import NumberingError, number_pattern

AUDIT_ACTIONS = (FORMAT_CHANGED, ADVANCED, ANSWERED)

_PKG_DIR = Path(__file__).resolve().parent
_NS = "numbering/admin/numbering/"

_ACTIONS = {
    "format": "Edit format",
    "advance": "Advance number",
    "after_restore": "After a restore",
}
_HISTORY = ListDefinition(
    key="numbering.history",
    fields=(ListFieldDefinition("at", "When", sortable=True),),
    default_sort="at",
    noun="entry",
    noun_plural="entries",
    #: Not a filter: every page link of one series' history carries it.
    extra_keys=("code",),
)
#: What the change history calls this module's entries.
AUDIT_WORDS = (
    LocalizedText(f"audit.{FORMAT_CHANGED}", "Format changed"),
    LocalizedText(f"audit.{ADVANCED}", "Number advanced"),
    LocalizedText(f"audit.{ANSWERED}", "Answered after a restore"),
    LocalizedText(f"audit.{ENTITY}", "Number series"),
    LocalizedText(f"audit.{ENTITY}.next_number", "Next number"),
    LocalizedText(f"audit.{ENTITY}.reason", "Reason"),
    *(
        LocalizedText(f"audit.{ENTITY}.{field}", label)
        for field, label in FIELD_LABELS.items()
    ),
)


def template_dir() -> Path:
    return _PKG_DIR / "templates"


@dataclass(frozen=True, slots=True)
class Side:
    """One plane's view of the person at the page."""

    db: Session
    scope: Scope
    on: date
    #: A date as this organisation writes it.
    shown: Callable[[date], str]
    can_format: bool
    can_advance: bool


def _staff(*codes: str) -> Callable[..., Side]:
    def side(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_permission(*codes)),
        on: date = Depends(page_date),
    ) -> Side:
        def may(permission: str) -> bool:
            return authorize_party(db, tenant=tenant, party=party, code=permission)

        return Side(
            db=db,
            scope=TenantScope(tenant.id),
            on=on,
            shown=lambda day: day.strftime(
                get_request_display(request, db).date_format
            ),
            can_format=may(FORMAT) and may(PUBLISH),
            can_advance=may(ADVANCE),
        )

    return side


def _changed(before: Any, after: Any) -> dict[str, tuple[Any, Any]]:
    return {
        field: (getattr(before, field), getattr(after, field))
        for field in FIELD_LABELS
        if getattr(before, field) != getattr(after, field)
    }


def _told(change: FormatChange) -> str:
    text = "; ".join(
        f"{FIELD_LABELS[field]} {shown_value(old) or 'none'}"
        f" to {shown_value(new) or 'none'}"
        for field, (old, new) in _changed(change.before, change.after).items()
    )
    return f"Scheduled change cancelled: {text}" if change.withdraws else text


def _entry_text(entry: admin.HistoryEntry) -> str:
    change, repair = entry.change, entry.repair
    if change is not None:
        return _told(change)
    assert repair is not None
    period = repair.period_key
    moved = f"Next number {repair.previous_next_value} to {repair.new_next_value}"
    if period != NO_PERIOD:
        moved += f" in {period}"
    return f"{moved}: {repair.reason}" if repair.reason else moved


def _history(request: Request, side: Side, code: str) -> dict[str, Any]:
    query = _HISTORY.query_from_request({**request.query_params, "code": code})

    def page_of(total: int) -> tuple[int, int]:
        nonlocal query
        query = query.with_page(PageMeta.from_query(query, total).page)
        return query.offset, query.per_page

    entries, total = admin.history(
        side.db, scope=side.scope, series_code=code, page_of=page_of
    )
    return {
        "history": [
            {
                "at": entry.at,
                "who": entry.by,
                "text": _entry_text(entry),
                "from": entry.change.effective_from if entry.change else None,
            }
            for entry in entries
        ],
        "history_query": query,
        "history_meta": PageMeta.from_query(query, total),
    }


def _form_url(request: Request, action: str, code: str, back: str) -> str:
    """The action's form for this series. Empty in an app that draws no list
    forms (no staff workspace)."""
    for route in iter_effective_routes(request.app.routes):
        name = route.name
        if isinstance(name, str) and name.endswith(":list_form_record"):
            path = request.url_for(name, code=CODE, action=action, record_id=code).path
            return f"{path}?{urlencode({'next': back})}"
    return ""


def _planned_change(side: Side, view: admin.SeriesView) -> list[dict[str, Any]] | None:
    if view.planned is None:
        return None
    try:
        new: str | None = admin.next_number(
            side.db, scope=side.scope, series_code=view.code, on=view.planned[0]
        )
    except NumberingError:
        new = None
    return [
        {"label": "Current", "text": view.next_number},
        {"label": "New", "text": new, "new": True},
        {"label": "From", "text": side.shown(view.planned[0])},
        {"label": "Existing numbers", "text": "Unchanged"},
    ]


def _actions(
    request: Request, side: Side, view: admin.SeriesView
) -> list[dict[str, str]]:
    back = f"{surface_path(request, 'detail')}?" + urlencode({"code": view.code})
    format_ = side.can_format and not view.fixed
    offered = (
        ("format", _ACTIONS["format"], format_ and view.planned is None),
        ("withdraw", "Cancel scheduled change", format_ and view.planned is not None),
        ("advance", _ACTIONS["advance"], side.can_advance),
        (
            "after_restore",
            _ACTIONS["after_restore"],
            side.can_advance
            and bool(
                admin.asked_after_restore(
                    side.db, scope=side.scope, series_code=view.code
                )
            ),
        ),
    )
    found = [
        {"code": code, "label": label, "url": _form_url(request, code, view.code, back)}
        for code, label, allowed in offered
        if allowed
    ]
    return [one for one in found if one["url"]]


def build_router(side: Callable[..., Callable[..., Side]]) -> APIRouter:
    router = APIRouter(prefix="/numbering", tags=["web"])
    list_slot(router, CODE, name=ROUTE, path="", permission=READ)

    @router.get("/series", name="detail", response_model=None)
    def series_detail(
        request: Request,
        code: str = Query(""),
        at: Side = Depends(side(READ)),
    ) -> Response:
        try:
            view = admin.series_view(at.db, scope=at.scope, series_code=code, on=at.on)
        except NumberingError as refused:
            if refused.code != "numbering.series_not_configured":
                raise
            return RedirectResponse(surface_path(request, ROUTE), status_code=303)
        return render(
            request,
            _NS + "detail.html",
            {
                "active_nav": "numbering.series",
                "back": surface_path(request, ROUTE),
                "series": view,
                "pattern": number_pattern(view.configuration),
                "reset": shown_value(view.configuration.reset_policy),
                "planned": _planned_change(at, view),
                "actions": _actions(request, at, view),
                **_history(request, at, code),
            },
        )

    return router


staff_router = build_router(_staff)

__all__ = [
    "ADVANCE",
    "AUDIT_ACTIONS",
    "AUDIT_WORDS",
    "FORMAT",
    "READ",
    "Side",
    "build_router",
    "staff_router",
    "template_dir",
]
