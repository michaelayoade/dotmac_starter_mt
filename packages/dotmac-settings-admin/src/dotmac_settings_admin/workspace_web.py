"""Routes of the settings workspace: landing, field pages, history, restore.

Thin: every decision lives in `workspace` and `service`. A page, its save and a
field's history ask for a signed-in member of staff and then the page's own
permission, or the change right of a field that shows itself to who may change
it; a field is changed only with that field's own manage permission.
The tools (restore, proposals, words, import, export) need the settings read or
manage permission as well.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_party, require_web_permission
from dotmac_kernel.web_surfaces import (
    SurfaceContext,
    qualified_route_name,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from dotmac_settings_admin import service, words_admin, workspace
from dotmac_settings_admin.access import access_from
from dotmac_settings_admin.router import MANAGE, READ, actor_from, may_approve
from dotmac_settings_admin.workspace_words import OWNER, default_words


async def _bind_pages(request: Request) -> None:
    workspace.bind(getattr(request.app.state, "settings_page_registry", None))


def _own(request: Request, local: str, **params: object) -> str:
    """A path to one of THIS module's routes, from any module's page."""
    context = getattr(request.state, "surface_context", SurfaceContext.empty())
    name = qualified_route_name(context.facet, OWNER, context.surface, local)
    return str(request.url_for(name, **params).path)


router = APIRouter(
    prefix="/settings", tags=["web"], dependencies=[Depends(_bind_pages)]
)
_T = "settings_admin/admin/settings_admin/"
logger = logging.getLogger(__name__)
_ERRORS = (BadRequestError, ConflictError, ForbiddenError)
FILTERS = ("all", "changed", "attention")
TOOLS = (
    ("flags", "tool_flags", READ),
    ("words", "tool_words", READ),
    ("import_form", "tool_import", MANAGE),
    ("export", "tool_export", READ),
)


async def _read_form(request: Request) -> FormData:
    return await request.form()


def _registry(request: Request) -> Any:
    registry = getattr(request.app.state, "settings_page_registry", None)
    if registry is None:
        raise NotFoundError("No settings pages are declared.")
    return registry


def _ui_words(words: workspace.Words) -> dict[str, str]:
    """The workspace's own words, with the tenant's renames over the defaults."""
    return {
        name: str(words.get(f"{OWNER}.{name}", text))
        for name, text in default_words().items()
    }


def _page_href(request: Request, registry: Any, page: Any) -> str:
    if page.route is None:
        return _own(request, "page", code=page.code)
    context = getattr(request.state, "surface_context", SurfaceContext.empty())
    name = qualified_route_name(
        context.facet, registry.owner(page.code), context.surface, page.route
    )
    return str(request.url_for(name).path)


class _Context:
    """What every workspace screen shares: words, the nav, the filters."""

    def __init__(
        self,
        request: Request,
        db: Session,
        tenant: Tenant,
        party: Party,
        active: str | None = None,
        query: str = "",
        current: str = "all",
    ) -> None:
        self.request, self.db, self.tenant, self.party = request, db, tenant, party
        self.registry = _registry(request)
        self.words = workspace.Words(
            getattr(request.app.state, "wording_registry", None), db, tenant.id
        )
        self.ui = _ui_words(self.words)
        self.groups = {
            g.code: self.words.text(g.title)
            for g in getattr(request.app.state, "settings_groups", ())
        }
        self.order = [g.code for g in getattr(request.app.state, "settings_groups", ())]
        self.active, self.query, self.current = active, query, current
        self._rows: dict[str, list[workspace.FieldRow]] = {}
        self.pages = self._readable_pages()

    def _readable_pages(self) -> list[Any]:
        pages = [
            p
            for p in self.registry.pages()
            if workspace.page_may_read(self.db, self.tenant, self.party, p)
        ]
        rank = {c: i for i, c in enumerate(self.order)}
        return sorted(pages, key=lambda p: (rank.get(p.group, 999), p.order, p.code))

    def overview(self, page: Any) -> list[Any]:
        """The values of a page the module draws itself, for counting, search and
        the lists; empty for a page the settings area draws."""
        if page.overview is None or not workspace.page_read(
            self.db, self.tenant, self.party, page
        ):
            return []
        owner = self.registry.owner(page.code)
        words = self.words

        class _Named(dict):
            def __missing__(self, name: str) -> str:
                return str(words.get(f"{owner}.{name}") or name)

        try:
            return list(page.overview(self.db, self.tenant.id, _Named()))
        except Exception:
            logger.warning("page %s overview unavailable", page.code)
            return []

    def rows(self, page: Any) -> list[workspace.FieldRow]:
        if page.code not in self._rows:
            self._rows[page.code] = workspace.build_rows(
                self.db, self.tenant, self.party, self.registry, page, self.words
            )
        return self._rows[page.code]

    def current_place(self) -> str | None:
        """The open page's group, for the heading above the filters and the closed
        phone menu; none when it only repeats the page's own title."""
        for page in self.pages:
            if page.code == self.active:
                group = self.groups.get(page.group, "")
                return group if group != self.words.text(page.title) else None
        return None

    def frame(self) -> dict[str, Any]:
        """What a page needs to sit inside the workspace frame."""
        return {
            "words": self.ui,
            "nav_groups": self.nav(),
            "filters": self.filters(),
            "search_url": _own(self.request, "index"),
            "query": self.query,
            "current": self.current_place(),
        }

    def nav(self) -> tuple[Any, ...]:
        """Groups with at least one page the person may open."""
        by_group: dict[str, list[dict[str, Any]]] = {}
        for page in self.pages:
            by_group.setdefault(page.group, []).append(
                {
                    "label": self.words.text(page.title),
                    "href": _page_href(self.request, self.registry, page),
                    "active": page.code == self.active,
                    "allowed": True,
                }
            )
        groups = [
            {"label": self.groups.get(code, ""), "pages": by_group[code]}
            for code in self.order
            if code in by_group and self.groups.get(code)
        ]
        tools = []
        for route, word, perm in TOOLS:
            if workspace._can(self.db, self.tenant, self.party, perm):
                tools.append(
                    {
                        "label": self.ui[word],
                        "href": _own(self.request, route),
                        "active": self.active == route,
                        "allowed": True,
                    }
                )
        if workspace._can(self.db, self.tenant, self.party, READ) and (
            workspace._can(self.db, self.tenant, self.party, "settings_admin.approve")
            or service.list_proposals(
                self.db,
                self.tenant.id,
                access_from(self.request, self.db, self.tenant, self.party),
            )
        ):
            tools.append(
                {
                    "label": self.ui["approvals"],
                    "href": _own(self.request, "proposals"),
                    "active": self.active == "proposals",
                    "allowed": True,
                }
            )
        if tools:
            groups.append({"label": self.ui["tools"], "pages": tools})
        # The group holding the open page starts open (the shared bar marks it).
        for g in groups:
            g["active"] = any(p["active"] for p in g["pages"])
        return tuple(g for g in groups if g["pages"])

    def filters(self) -> list[dict[str, Any]]:
        counts = {"all": 0, "changed": 0, "attention": 0}
        for page in self.pages:
            if page.route is not None:
                for item in self.overview(page):
                    counts["all"] += 1
                    counts["changed"] += int(item.source == "company")
                continue
            for row in self.rows(page):
                counts["all"] += 1
                counts["changed"] += int(row.changed)
                counts["attention"] += int(row.attention)
        base = _own(self.request, "index")
        words = {
            "all": self.ui["all"],
            "changed": self.ui["changed"],
            "attention": self.ui["attention"],
        }
        return [
            {
                "label": words[name],
                "href": base if name == "all" else f"{base}?filter={name}",
                "active": name == self.current and not self.query,
                "count": counts[name],
            }
            for name in FILTERS
        ]

    def render(
        self, template: str, extra: dict[str, Any], status: int = 200
    ) -> HTMLResponse:
        ctx = {"active_nav": "settings", **self.frame(), **extra}
        return render(self.request, _T + template, ctx, status_code=status)


@router.get("", response_model=None, name="index")
def index(
    request: Request,
    q: str = "",
    filter: str = "all",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> HTMLResponse | RedirectResponse:
    current = filter if filter in FILTERS else "all"
    q = q.strip()[:100]
    ctx = _Context(request, db, tenant, party, query=q, current=current)
    if not ctx.pages:
        raise ForbiddenError("You may not open this page.")
    if not q and current == "all":
        first = next(iter(ctx.pages), None)
        if first is not None:
            return RedirectResponse(
                _page_href(request, ctx.registry, first), status_code=303
            )
    hits = []
    for page in ctx.pages:
        title = ctx.words.text(page.title)
        href = _page_href(request, ctx.registry, page)
        if page.route is not None or not page.fields:
            items = ctx.overview(page)
            matched = bool(q) and workspace.search_matches(
                ctx.registry, ctx.words, q, page, ctx.groups
            )
            for item in items:
                if current == "changed" and item.source != "company":
                    continue
                if current == "attention":
                    continue
                if q and not matched and q.lower() not in item.label.lower():
                    continue
                hits.append(
                    {
                        "label": item.label,
                        "page": title,
                        "href": href,
                        "source": ctx.ui["source_" + item.source],
                        "value": "" if item.secret else item.value,
                    }
                )
            if not items and q and matched:
                hits.append(
                    {
                        "label": title,
                        "page": ctx.groups.get(page.group, ""),
                        "href": href,
                        "source": "",
                        "value": "",
                    }
                )
            continue
        for row in ctx.rows(page):
            if current == "changed" and not row.changed:
                continue
            if current == "attention" and not row.attention:
                continue
            if q and q.lower() not in (row.label + " " + title).lower():
                if not workspace.search_matches(
                    ctx.registry, ctx.words, q, page, ctx.groups
                ):
                    continue
            hits.append(
                {
                    "label": row.label,
                    "page": title,
                    "href": href,
                    "source": ctx.ui["source_" + row.state],
                    "value": "" if row.secret else row.value,
                }
            )
    return ctx.render("workspace.html", {"hits": hits})


def _page_or_404(ctx: _Context, code: str) -> Any:
    for page in ctx.pages:
        if page.code == code:
            return page
    if any(p.code == code for p in ctx.registry.pages()):
        raise ForbiddenError("You may not open this page.")
    raise NotFoundError("Unknown settings page.")


def _notice_href(ctx: _Context, notice: str | None) -> str | None:
    """A "Waiting for approval" notice links to the approvals list, for who may
    open it."""
    if (
        notice is not None
        and notice == ctx.ui["proposed"]
        and workspace._can(ctx.db, ctx.tenant, ctx.party, READ)
    ):
        return _own(ctx.request, "proposals")
    return None


def _standing(ctx: _Context, page: Any) -> str:
    if not page.standing or not workspace.page_read(
        ctx.db, ctx.tenant, ctx.party, page
    ):
        return ""
    said = page.standing(ctx.db, ctx.tenant.id)
    if said is None:
        return ""
    words, values = said
    return str(ctx.words.text(words)).format(**values)


def _draw_page(
    ctx: _Context,
    page: Any,
    *,
    errors: dict[int, str] | None = None,
    notice: str | None = None,
    submitted: dict[str, str] | None = None,
    status: int = 200,
) -> HTMLResponse:
    rows = ctx.rows(page)
    for row in rows:
        if errors and row.index in errors:
            row.error = errors[row.index]
        if submitted and not row.secret and f"v_{row.token}" in submitted:
            row.value = submitted[f"v_{row.token}"]
    return ctx.render(
        "page.html",
        {
            "heading": ctx.words.text(page.title),
            "rows": rows,
            "sections": workspace.sections_of(ctx.registry, ctx.words, page, rows),
            "version": workspace.version_of(ctx.db, ctx.tenant.id, page),
            "notice": notice,
            "standing": _standing(ctx, page),
            "notice_href": _notice_href(ctx, notice),
            "notice_label": ctx.ui["approvals"],
            "can_save": any(r.writable for r in rows),
            "history_href": lambda r: _own(
                ctx.request, "field_history", code=page.code, index=r.token
            ),
            "form_action": _own(ctx.request, "page_save", code=page.code),
            "reason_value": (submitted or {}).get("reason", ""),
        },
        status,
    )


@router.get("/page/{code}", response_model=None, name="page")
def page_view(
    request: Request,
    code: str,
    saved: str = "",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> HTMLResponse | RedirectResponse:
    ctx = _Context(request, db, tenant, party, active=code)
    page = _page_or_404(ctx, code)
    if page.route is not None:
        return RedirectResponse(
            _page_href(request, ctx.registry, page), status_code=303
        )
    notice = (
        ctx.ui["saved"]
        if saved == "1"
        else (ctx.ui["proposed"] if saved == "2" else None)
    )
    return _draw_page(ctx, page, notice=notice)


@router.post("/page/{code}", response_model=None, name="page_save")
def page_save(
    request: Request,
    code: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
    form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    ctx = _Context(request, db, tenant, party, active=code)
    page = _page_or_404(ctx, code)
    data = {k: str(v) for k, v in form.items() if isinstance(v, str)}
    if not any(r.writable for r in ctx.rows(page)):
        raise ForbiddenError("You may not change this page.")
    result = workspace.save_page(
        db,
        tenant,
        party,
        ctx.registry,
        page,
        ctx.words,
        data,
        actor_from(request, party, db, tenant),
        may_approve(db, tenant, party),
    )
    ctx._rows.clear()
    if result.stale:
        who = result.stale_by or ctx.ui["a_colleague"]
        return _draw_page(ctx, page, notice=ctx.ui["stale"].format(who=who), status=409)
    if result.refused:
        return _draw_page(ctx, page, notice=ctx.ui["refused"], status=403)
    if result.reason_missing:
        return _draw_page(
            ctx, page, notice=ctx.ui["reason_required"], submitted=data, status=200
        )
    if result.errors:
        return _draw_page(
            ctx, page, errors=result.errors, notice=ctx.ui["refused"], submitted=data
        )
    if not result.saved and not result.proposed:
        return _draw_page(ctx, page, notice=ctx.ui["nothing_changed"])
    url = _own(request, "page", code=code)
    marker = "2" if result.proposed else "1"
    response = RedirectResponse(f"{url}?saved={marker}", status_code=303)
    response.headers["HX-Redirect"] = f"{url}?saved={marker}"
    return response


def _field(ctx: _Context, page: Any, token: str) -> workspace.FieldRow:
    for row in ctx.rows(page):
        if row.token == token:
            return row
    raise NotFoundError("Unknown setting.")


@router.get("/page/{code}/history/{index}", name="field_history")
def field_history(
    request: Request,
    code: str,
    index: str,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_party),
) -> HTMLResponse:
    return _history(request, db, tenant, party, code, index)


def _history(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    code: str,
    index: str,
    *,
    notice: str | None = None,
    status: int = 200,
) -> HTMLResponse:
    ctx = _Context(request, db, tenant, party, active=code)
    page = _page_or_404(ctx, code)
    row = _field(ctx, page, index)
    entries = workspace.history_rows(
        ctx.db, tenant.id, page, row, ctx.words, ctx.registry
    )
    return ctx.render(
        "field_history.html",
        {
            "heading": row.label,
            "entries": entries,
            # restoring keeps its own right: no button that would be refused
            "can_restore": row.writable and workspace._can(db, tenant, party, MANAGE),
            "back_href": _own(request, "page", code=code),
            "restore_href": lambda e: _own(
                request, "page_restore", code=code, history_id=e["id"]
            ),
            "notice": notice,
        },
        status,
    )


@router.post(
    "/page/{code}/restore/{history_id}", response_model=None, name="page_restore"
)
def page_restore(
    request: Request,
    code: str,
    history_id: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
    form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    ctx = _Context(request, db, tenant, party, active=code)
    page = _page_or_404(ctx, code)
    if not any(r.writable for r in ctx.rows(page)):
        raise ForbiddenError("You may not change this page.")
    try:
        workspace.restore_change(
            db,
            tenant,
            ctx.registry,
            page,
            history_id,
            actor_from(request, party, db, tenant),
            ctx.ui["restore_reason"],
            may_approve(db, tenant, party),
            writable={(r.area, r.key) for r in ctx.rows(page) if r.writable},
        )
    except _ERRORS as exc:
        return _draw_page(ctx, page, notice=str(exc), status=400)
    return RedirectResponse(
        _own(request, "page", code=code) + "?saved=1", status_code=303
    )


@router.get("/proposals", name="proposals")
def proposals(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> HTMLResponse:
    return _proposals(request, db, tenant, party)


def _proposals(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    *,
    notice: str | None = None,
) -> HTMLResponse:
    ctx = _Context(request, db, tenant, party, active="proposals")
    items = []
    for p in service.list_proposals(
        db, tenant.id, access_from(request, db, tenant, party)
    ):
        items.append(
            {
                "label": workspace.proposal_label(ctx.registry, ctx.words, p),
                "reason": p.get("reason", ""),
                "id": p["id"],
                "values": workspace.proposal_values(
                    db, tenant.id, ctx.registry, ctx.words, p
                ),
            }
        )
    return ctx.render(
        "proposals.html",
        {
            "items": items,
            "can_approve": may_approve(db, tenant, party),
            "decide_href": lambda i, d: _own(
                request, "decide", proposal_id=i, decision=d
            ),
            "notice": notice,
        },
    )


def frame_context(
    request: Request, db: Session, tenant: Tenant, party: Party, active: str
) -> dict[str, Any]:
    """The workspace frame for a page another module draws itself (Brand): the
    same left menu, search and filters as every settings page. Offered to the
    app through the manifest's ``settings_workspace``."""
    return {"workspace": _Context(request, db, tenant, party, active=active).frame()}


def named_plan(
    request: Request, db: Session, tenant: Tenant, party: Party, plan: Any
) -> Any:
    """An import plan with each entry named by its declared word, never its key."""
    if plan is None:
        return None
    ctx = _Context(request, db, tenant, party, active="import_form")
    entries = [
        {
            "line": e.line,
            "label": workspace.proposal_label(
                ctx.registry, ctx.words, {"domain": e.domain, "key": e.key}
            )
            if e.detail != "undeclared setting"
            else "",
            "status": e.status,
            "detail": e.detail,
        }
        for e in plan.entries
    ]
    return {"entries": entries, "ok": plan.ok, "digest": plan.digest}


# ── Words ───────────────────────────────────────────────────────────────────


def _words_page(
    ctx: _Context,
    module: str,
    q: str,
    *,
    notice: str | None = None,
    errors: dict[str, str] | None = None,
    status: int = 200,
) -> HTMLResponse:
    registry = getattr(ctx.request.app.state, "wording_registry", None)
    mods = words_admin.modules(registry)
    shown = module if module in mods else (mods[0] if mods else "")
    groups = (
        words_admin.search_all(ctx.db, registry, ctx.tenant.id, q)
        if q
        else (
            [(shown, words_admin.rows_of(ctx.db, registry, ctx.tenant.id, shown))]
            if shown
            else []
        )
    )
    return render(
        ctx.request,
        _T + "words.html",
        {
            "workspace": ctx.frame(),
            "modules": mods,
            "labels": {m: words_admin.module_label(registry, m) for m in mods},
            "module": shown,
            "q": q,
            "groups": groups,
            "version": {
                m: words_admin.version_of(ctx.db, ctx.tenant.id, m) for m, _ in groups
            },
            "can_save": workspace._can(ctx.db, ctx.tenant, ctx.party, MANAGE),
            "notice": notice,
            "notice_href": _notice_href(ctx, notice),
            "notice_label": ctx.ui["approvals"],
            "errors": errors or {},
            "form_action": _own(ctx.request, "words_save"),
            "words_href": _own(ctx.request, "words"),
        },
        status_code=status,
    )


@router.get("/words", response_model=None, name="words")
def words_page(
    request: Request,
    module: str = "",
    q: str = "",
    saved: str = "",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> HTMLResponse:
    ctx = _Context(request, db, tenant, party, active="words")
    return _words_page(
        ctx,
        module,
        q.strip()[:100],
        notice=ctx.ui["saved"]
        if saved == "1"
        else (ctx.ui["proposed"] if saved == "2" else None),
    )


@router.post("/words", response_model=None, name="words_save")
def words_save(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(MANAGE)),
    form: FormData = Depends(_read_form),
) -> HTMLResponse | RedirectResponse:
    ctx = _Context(request, db, tenant, party, active="words")
    registry = getattr(request.app.state, "wording_registry", None)
    module = str(form.get("module", ""))
    data = {k: str(v) for k, v in form.items() if isinstance(v, str)}
    if registry is None:
        raise ForbiddenError("There are no words to change.")
    result = words_admin.save(
        db,
        tenant,
        party,
        registry,
        module,
        data,
        actor_from(request, party, db, tenant),
        may_approve(db, tenant, party),
    )
    if result.stale:
        return _words_page(
            ctx,
            module,
            "",
            notice=ctx.ui["stale"].format(who=ctx.ui["a_colleague"]),
            status=409,
        )
    if result.refused:
        return _words_page(ctx, module, "", notice=ctx.ui["refused"], status=403)
    if result.reason_missing:
        return _words_page(ctx, module, "", notice=ctx.ui["reason_required"])
    if result.errors:
        return _words_page(
            ctx,
            module,
            "",
            notice=ctx.ui["refused"],
            errors={**result.errors, **result.field_errors},
        )
    marker = "2" if result.proposed else "1"
    url = _own(request, "words") + f"?module={module}&saved={marker}"
    response = RedirectResponse(url, status_code=303)
    response.headers["HX-Redirect"] = url
    return response
