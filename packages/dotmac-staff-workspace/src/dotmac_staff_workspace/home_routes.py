"""The home's figures: read through each list's one reader, isolated one by one.

A figure whose list is not mounted, whose reader fails or is slow, shows
"unavailable" with Retry. No figures, no lists, or any failure here leaves the
rest of the home as it was.
"""

from __future__ import annotations

import logging
from typing import Any

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.lists import Figure, FigureSpec
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_ui.figures import DEFAULT_LEVELS, LevelView
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from dotmac_staff_workspace import service
from dotmac_staff_workspace.home_figures import (
    FigureHidden,
    FigureValue,
    amount_text,
    build_levels,
    figure_guard,
    visible_figures,
)
from dotmac_staff_workspace.list_links import ROUTE_NAMES, safe_code
from dotmac_staff_workspace.list_routes import open_list, staff_path
from dotmac_staff_workspace.list_runtime import ALL, TAB
from dotmac_staff_workspace.list_words import WordBook
from dotmac_staff_workspace.web import ACCESS, NO_STORE, not_available

_log = logging.getLogger(__name__)
_NS = "staff_workspace/"

router = APIRouter(tags=["web"])


def home_slots(
    request: Request, db: Session, tenant: Tenant, party: Party
) -> tuple[dict[str, str], ...]:
    """One empty slot per level that has a figure this person may see: key, label
    and the address that fills it. Nothing is read here, so a slow figure can
    never hold the home; each level loads apart and a failure stays inside it."""
    registry = getattr(request.app.state, "list_registry", None)
    if not registry or not registry.figures():
        return ()
    try:
        holds = service.holds_for(db, tenant, party)
        path = staff_path(request)
        from dotmac_kernel.wording import load_words

        wording = getattr(request.app.state, "wording_registry", None)
        loading = (
            WordBook(wording, db, tenant.id, load_words).mine("figures_loading")
            if wording is not None
            else ""
        )
        shown = {f.level for f in visible_figures(registry, holds)}
        declared = {d.key: d for d in DEFAULT_LEVELS}
        keys = sorted(
            shown, key=lambda k: (declared[k].order if k in declared else 99, k)
        )
        return tuple(
            {
                "key": key,
                "label": declared[key].label if key in declared else key,
                "url": path(ROUTE_NAMES["figures"], level=safe_code(key)),
                "loading": loading,
            }
            for key in keys
        )
    except Exception:  # the home never breaks on its figures
        _log.warning("home figure slots unavailable", exc_info=True)
        return ()


def home_levels(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    *,
    only_level: str | None = None,
) -> tuple[LevelView, ...]:
    """The levels to draw; empty when nothing is installed or anything fails."""
    registry = getattr(request.app.state, "list_registry", None)
    wording = getattr(request.app.state, "wording_registry", None)
    if not registry or wording is None or not registry.figures():
        return ()
    try:
        from dotmac_kernel.wording import load_words

        holds = service.holds_for(db, tenant, party)
        words = WordBook(wording, db, tenant.id, load_words)
        path = staff_path(request)
        owners = {
            f.label.message_id: registry.figure_owner(f.key) for f in registry.figures()
        }

        def read(figure: FigureSpec) -> FigureValue:
            opened = open_list(request, db, tenant, party, figure.list_code)
            if opened is None:
                raise LookupError(figure.list_code)
            query = opened.definition.build_query(search=None, filters=figure.filters)
            with figure_guard(db):
                if figure.kind == "count":
                    number = opened.spec.reader.count(opened.ctx, query)
                    return FigureValue(str(int(number)))
                # An amount: the database adds it up, per currency.
                reader: Any = opened.spec.reader
                card = Figure(
                    figure.label, dict(figure.filters), figure.amount_column or ""
                )
                found = reader.figure(
                    opened.ctx,
                    opened.definition.build_query(search=None, filters={}),
                    card,
                )
            if found is None:
                raise FigureHidden(figure.key)
            return FigureValue(
                " · ".join(amount_text(currency, value) for currency, value in found),
                figure.period or "",
                figure.comparison or "",
            )

        def address(figure: FigureSpec) -> str:
            opened = open_list(request, db, tenant, party, figure.list_code)
            if opened is None:
                return ""
            query = opened.definition.build_query(search=None, filters=figure.filters)
            if opened.opening_tab() is not None:
                # the figure counted what its own filters say, not the opening tab
                query = query.with_extras({TAB: ALL})
            return query.url(opened.page_path)

        def retry(figure: FigureSpec) -> str:
            return path(ROUTE_NAMES["figures"], level=safe_code(figure.level))

        return build_levels(
            registry,
            holds,
            read=read,
            label=lambda text: words.text(text, owners[text.message_id]),
            address=address,
            retry=retry,
            only_level=only_level,
        )
    except Exception:  # the home never breaks on its figures
        _log.warning("home figures unavailable", exc_info=True)
        return ()


@router.get("/figures/{level}", name=ROUTE_NAMES["figures"], response_model=None)
def home_figures(
    request: Request,
    level: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(ACCESS)),
) -> Response:
    try:
        safe_code(level)
    except ValueError:
        return not_available()
    if not request.headers.get("HX-Request"):
        return RedirectResponse(
            staff_path(request)("home"), status_code=303, headers=dict(NO_STORE)
        )
    levels = home_levels(request, db, tenant, party, only_level=level)
    response: Any = render(
        request, _NS + "_figures.html", {"levels": levels, "words": figure_words()}
    )
    response.headers.update(NO_STORE)
    return response


def figure_words() -> dict[str, str]:
    from dotmac_ui.words import LIST_WORDS

    return dict(LIST_WORDS)
