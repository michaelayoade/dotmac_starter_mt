"""The shared list routes: one generic set of handlers over the ``ListRegistry``.

A module declares a ``ListSpec`` and mounts ``shared_list_router(code)`` at the
route name the spec names; it writes no list handler of its own. The page is
drawn here with the shared parts; export, bulk, confirmation, personal columns
and the home figures are the other routes in this file.

Every route: needs ``staff_workspace.access`` and the list's own permission (a
person who may not, and an unknown list, get the same plain 404); runs as plain
``def``; sends ``Cache-Control: private, no-store``; writes only through a form
that carries the CSRF token (the surface runtime checks it on every unsafe route).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any, Final
from urllib.parse import quote, urlencode

from dotmac_kernel.datasets import RESERVED_PREFIX
from dotmac_kernel.doctype_resource import kept_references, resource_of
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import (
    FilterRefused,
    ListContext,
    ListRegistry,
    ListSpec,
    Rights,
    TabSpec,
    asked_fields,
    read_filters,
)
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.page_types import planning_of
from dotmac_kernel.person_picture import is_staff_person, pictures_of
from dotmac_kernel.templating import render, titled
from dotmac_kernel.web_deps import safe_next_url
from dotmac_kernel.web_surfaces import qualified_route_name
from dotmac_kernel.wording import (
    ColumnCatalogueSpec,
    EffectiveColumns,
    load_effective_columns,
    load_words,
)
from dotmac_ui.figures import FigureView
from dotmac_ui.lists import ListDefinition, ListQuery, PageMeta
from dotmac_ui.tables import SelectionView, columns_panel
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.routing import NoMatchFound

from dotmac_staff_workspace import list_view, saved_views, service
from dotmac_staff_workspace.home_figures import figure_guard
from dotmac_staff_workspace.list_links import ListLinks, safe_code
from dotmac_staff_workspace.list_runtime import (
    ALL,
    BOARD,
    PEEK,
    SELECT,
    TAB,
    VIEW,
    VIEWS,
    list_definition,
    make_context,
    own_ids_for,
    parse_query,
    permission_codes,
)
from dotmac_staff_workspace.list_words import OWNER, WordBook
from dotmac_staff_workspace.web import ACCESS, NO_STORE, not_available

_log = logging.getLogger(__name__)
_NS = "staff_workspace/"

SELECT_ALL = "all"

__all__ = [
    "ListRegistryMissing",
    "Opened",
    "list_page_path",
    "open_list",
    "list_page_handler",
    "staff_path",
]

#: How many seconds a tab count may take before it reads "Unavailable".
TAB_COUNT_SECONDS = 2.0


class ListRegistryMissing(RuntimeError):
    """The app has no list registry (no module declares a list)."""


def staff_path(request: Request) -> Callable[..., str]:
    """Builds the address of a staff-workspace route from any page of the staff
    surface, whichever module's page is being drawn."""
    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""

    def path(local: str, **params: object) -> str:
        name = qualified_route_name(facet, OWNER, "staff", local) if facet else local
        return str(request.url_for(name, **params).path)

    return path


def _module_page(request: Request, owner: str, route: str) -> str:
    """The mounted name of a module's own page, from any page of the facet: the
    page being drawn may stand in another module's surface."""
    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""
    if not facet:
        return route
    cache: dict[tuple[str, str, str], str] = request.app.state.__dict__.setdefault(
        "_module_pages", {}
    )
    key = (facet, owner, route)
    if key not in cache:
        from dotmac_kernel.effective_routes import iter_effective_routes

        prefix = f"web:{facet}:{owner}:"
        found = [
            one.name
            for one in iter_effective_routes(request.app.routes)
            if isinstance(one.name, str)
            and one.name.startswith(prefix)
            and one.name.endswith(f":{route}")
            and one.name.count(":") == 4
        ]
        if len(found) != 1:
            raise LookupError("a module's page is not mounted exactly once")
        cache[key] = found[0]
    return cache[key]


def list_page_path(request: Request, spec: ListSpec, owner: str) -> str:
    """The address of the list's own page (its module's route)."""
    return str(request.url_for(_module_page(request, owner, spec.route)).path)


@dataclass(frozen=True, slots=True)
class Opened:
    """Everything a shared route needs about one list for one person."""

    spec: ListSpec
    owner: str
    ctx: ListContext
    holds: Callable[[Rights], bool]
    words: WordBook
    catalogue: ColumnCatalogueSpec
    definition: ListDefinition
    links: ListLinks
    page_path: str
    wording: Any
    request: Request
    db: Session
    tenant: Tenant
    party: Party

    def label(self, text: Any) -> str:
        return self.words.text(text, self.owner)

    def columns(self) -> EffectiveColumns:
        return load_effective_columns(
            self.db,
            self.wording,
            self.spec.columns,
            tenant_id=self.tenant.id,
            person_id=self.party.id,
            can_see=self.holds,
        )

    def record_reads(self) -> dict[str, str]:
        """Which permission reads each declared record kind (for record filters:
        a filter by a customer is refused to someone who may not read customers)."""
        registry = getattr(self.request.app.state, "record_registry", None)
        return dict(registry.read_permissions()) if registry else {}

    def opening_tab(self) -> TabSpec | None:
        """The tab the plain address opens, when this person may filter by it."""
        may = self.definition.filterable_keys
        return next(
            (t for t in self.spec.tabs if t.opens and set(t.filters) <= set(may)),
            None,
        )

    def opened_tab(self, query: ListQuery, params: list[tuple[str, str]]) -> ListQuery:
        """An address that says nothing about the tabs opens the opening tab. One
        that names a tab filter, even an empty one, or ``tab=all`` is taken as it
        says; the result keeps ``tab=all`` so that its links are taken so too."""
        tab = self.opening_tab()
        if tab is None:
            return query
        named = {key for key, _ in params} & list_view.tab_keys(self.spec)
        if not named and query.extra_value(TAB) != ALL:
            opened = query.with_filters(tab.filters).with_page(query.page)
            query = opened
        return query.with_extras({TAB: ALL})

    def query(self, params: list[tuple[str, str]]) -> ListQuery:
        """The query a web request asks for. A choice that is not one of the
        offered values is dropped (a followed link never errors); the rest of the
        state stays."""
        query = self.opened_tab(parse_query(self.definition, params), params)
        _, ignored = read_filters(
            self.ctx,
            self.spec,
            dict(query.filters),
            strict=False,
            record_reads=self.record_reads(),
        )
        if not ignored:
            return query
        return query.with_filters({key: None for key in ignored})

    def dropped(self, params: list[tuple[str, str]]) -> bool:
        """Whether the address asks for a filter ``query`` leaves out: one this
        person may not use, or a value (a record) they are not offered. The
        rest would then be drawn as if it were the filtered list."""
        asked = self.opened_tab(parse_query(self.definition, params), params)
        _, ignored = read_filters(
            self.ctx,
            self.spec,
            dict(asked.filters),
            strict=False,
            record_reads=self.record_reads(),
        )
        declared = self.request.app.state.list_registry.get(self.spec.code).filters
        known = {f.key for f in declared}
        return bool(ignored) or any(
            value.strip()
            and (key in known or key.startswith(RESERVED_PREFIX))
            and key not in self.definition.filterable_keys
            for key, value in params
        )

    def strict_query(self, params: list[tuple[str, str]]) -> ListQuery:
        """The query an export or a bulk selection acts on: a name the list does not
        declare, a repeated name or an unreadable value raises ``ValueError``, so
        it can never widen to every record. Page state is dropped."""
        query = self.opened_tab(
            self.definition.query_from_params(params), params
        ).with_extras({PEEK: None, SELECT: None, VIEW: None})
        try:
            read_filters(
                self.ctx,
                self.spec,
                dict(query.filters),
                strict=True,
                record_reads=self.record_reads(),
            )
        except FilterRefused as exc:
            raise ValueError(str(exc)) from exc
        return query


def open_list(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    code: str,
    *,
    permission: str | None = None,
) -> Opened | None:
    """The list for this person, or ``None`` (the caller answers the one plain
    404): unknown, malformed, no list registry, no wording, or not permitted."""
    registry: ListRegistry | None = getattr(request.app.state, "list_registry", None)
    wording = getattr(request.app.state, "wording_registry", None)
    if not registry or wording is None:
        return None
    try:
        safe_code(code)
        spec = registry.get(code)
        owner = registry.owner(code)
        catalogue = wording.catalogue_map()[spec.columns][1]
    except (KeyError, ValueError):
        return None
    holds = service.holds_for(db, tenant, party)
    if not holds(spec.read) or (permission is not None and not holds(permission)):
        return None
    words = WordBook(wording, db, tenant.id, load_words)
    declared = getattr(spec.reader, "declared", None)
    if declared is not None:
        # A list declared from data asks for its columns and filters each time.
        asked = make_context(
            db, tenant.id, party, holds, permission_codes(spec, catalogue)
        )
        columns, filters, tabs = declared(asked)
        if columns != catalogue.columns:
            catalogue = replace(catalogue, columns=columns)
        wording = wording.with_catalogue(catalogue)
        if filters != spec.filters or tabs != spec.tabs:
            spec = replace(spec, filters=filters, tabs=tabs)
    # The person's own rows per page (else the tenant's, else the list's) is the
    # default size of every page they open; an explicit per_page still wins.
    own = load_effective_columns(
        db,
        wording,
        spec.columns,
        tenant_id=tenant.id,
        person_id=party.id,
        can_see=holds,
    )
    definition = list_definition(
        spec,
        catalogue,
        lambda text: words.text(text, owner),
        search_label=words.mine("search"),
        can_see=holds,
        page_size=own.page_size,
    )
    records = getattr(request.app.state, "record_registry", None)
    codes = permission_codes(spec, catalogue)
    if records:
        # a record filter is allowed to someone who may read that kind of record
        codes = codes | frozenset(records.read_permissions().values())
    ctx = make_context(db, tenant.id, party, holds, codes)
    try:
        page_path = list_page_path(request, spec, owner)
    except Exception:  # an unmounted list is unavailable, never half drawn
        _log.warning("list %s is not mounted", spec.code, exc_info=True)
        return None
    links = ListLinks(staff_path(request), code, page_path)
    # a form or confirmation of this list keeps the list's place in the menu
    if getattr(request.state, "menu_path", None) is None:
        request.state.menu_path = page_path
    return Opened(
        spec,
        owner,
        ctx,
        holds,
        words,
        catalogue,
        definition,
        links,
        page_path,
        wording,
        request,
        db,
        tenant,
        party,
    )


def _no_store(response: Response) -> Response:
    response.headers.update(NO_STORE)
    return response


def render_page(
    request: Request, name: str, context: dict[str, Any], status: int = 200
):
    return _no_store(render(request, _NS + name, context, status_code=status))


def back_to(opened: Opened, request: Request) -> str:
    """The list as the person left it (filters, tab, sort, page, view), read back
    through the same strict reader as any list address; anything else is the plain
    list."""
    from urllib.parse import parse_qsl

    raw = request.query_params.get("back") or ""
    if not raw or len(raw) > 2000:
        return opened.page_path
    pairs = parse_qsl(raw, keep_blank_values=True)
    try:
        query = opened.strict_query(pairs)
    except ValueError:
        return opened.page_path
    view = dict(pairs).get(VIEW)
    if view in (*VIEWS, BOARD):
        query = query.with_extras({VIEW: view})
    return query.url(opened.page_path)


def notice(opened: Opened, message: str, status: int) -> HTMLResponse:
    """A page that says one thing and links back to the list."""
    return render_page(
        opened.request,
        "notice.html",
        {
            **titled(opened.request, opened.label(opened.spec.title)),
            "message": message,
            "back_url": back_to(opened, opened.request),
            "back_label": opened.words.mine("back"),
        },
        status,
    )


def _count(opened: Opened, query: ListQuery) -> int | None:
    try:
        with figure_guard(opened.db, TAB_COUNT_SECONDS):
            return int(opened.spec.reader.count(opened.ctx, query))
    except Exception:  # a count that cannot be read says so; it is never zero
        _log.warning("list %s count unavailable", opened.spec.code, exc_info=True)
        return None


def _counts(
    opened: Opened, query: ListQuery, tabs: list[Any]
) -> list[int | None] | None:
    """Every tab's count in one read; ``None``: this reader counts one by one."""
    together = getattr(opened.spec.reader, "tab_counts", None)
    if together is None:
        return None
    try:
        with figure_guard(opened.db, TAB_COUNT_SECONDS):
            return list(together(opened.ctx, query, tabs))
    except Exception:
        _log.warning("list %s counts unavailable", opened.spec.code, exc_info=True)
        return [None] * len(tabs)


#: A card that could not be read.
_UNREAD: Final = object()


def _card_reads(opened: Opened, query: ListQuery) -> list[Any]:
    """Each card's ``[(currency, number)]``, ``None`` for one the person may not
    see, ``_UNREAD`` for one that cannot be read. The counting cards are read
    together, so their number does not add statements."""
    spec = opened.spec
    reader: Any = spec.reader  # it has ``figure``: the spec says so
    reads: list[Any] = [_UNREAD] * len(spec.cards)

    def guarded(read: Callable[[], None]) -> None:
        try:
            with figure_guard(opened.db, TAB_COUNT_SECONDS):
                read()
        except Exception:
            _log.warning("list %s card unavailable", spec.code, exc_info=True)

    together: Any = getattr(reader, "card_counts", None)
    counting = [n for n, card in enumerate(spec.cards) if not card.total]

    def count() -> None:
        cards = [spec.cards[n] for n in counting]
        for n, number in zip(counting, together(opened.ctx, query, cards), strict=True):
            reads[n] = None if number is None else [("", number)]

    if together is not None and counting:
        guarded(count)
    else:
        counting = []
    for n, card in enumerate(spec.cards):
        if n not in counting:

            def one(n: int = n, card: Any = card) -> None:
                reads[n] = reader.figure(opened.ctx, query, card)

            guarded(one)
    return reads


def _cards(opened: Opened, query: ListQuery, label: Any) -> list[FigureView]:
    """The list's summary cards over what it shows. A card that cannot be read
    says so; one the person may not see is not there."""
    found: list[FigureView] = []
    for card, read in zip(opened.spec.cards, _card_reads(opened, query), strict=True):
        word = label(card.label)
        if read is _UNREAD:
            again = query.url(opened.page_path)
            found.append(FigureView(word, state="unavailable", retry_href=again))
        elif read is not None:
            href = _card_records(opened, query, card.filters)
            found += [
                FigureView(word, f"{code} {amount:,}".strip(), href=href)
                for code, amount in read
            ]
    return found


def _card_records(opened: Opened, query: ListQuery, filters: Any) -> str:
    """Where a card's records are: the list at the same filters and the card's.
    Nothing when it adds none, or when one address cannot say both."""
    held = dict(query.filters)
    if any(held.get(key, value) != value for key, value in filters.items()):
        return ""
    if all(key in held for key in filters):
        return ""
    target = opened.definition.build_query(
        search=query.search,
        filters={**held, **filters},
        sort_by=query.sort_by,
        sort_dir=query.sort_dir,
    )
    if opened.opening_tab() is not None:
        target = target.with_extras({TAB: ALL})
    return target.url(opened.page_path)


def list_address(opened: Opened, filters: Mapping[str, str]) -> str:
    """The list's page at these filters; the plain page where it has not got
    them."""
    try:
        query = opened.definition.build_query(search=None, filters=dict(filters))
    except ValueError:
        return opened.page_path
    if opened.opening_tab() is not None:
        query = query.with_extras({TAB: ALL})
    return query.url(opened.page_path)


def _linked(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """A link that names a list and filters gets that list's address."""
    out = []
    for row in rows:
        named = {
            key: value
            for key, value in row.items()
            if isinstance(value, Mapping) and "list" in value
        }
        for key, value in named.items():
            other = open_list(request, db, tenant, party, str(value["list"]))
            if other is None:
                href = ""
            elif "action" in value:  # one record's own action
                action = other.spec.action(str(value["action"]))
                address = (
                    other.links.form
                    if action.fields and not action.confirm
                    else other.links.confirm
                )
                href = address(
                    action.code, str(value["record"]), value.get("version") or None
                )
            else:
                href = list_address(other, value.get("filters", {}))
            row = {**row, key: {"label": value["label"], "href": href}}
        out.append(row)
    return out


def draw_list(request: Request, db: Session, tenant: Tenant, party: Party, code: str):
    opened = open_list(request, db, tenant, party, code)
    if opened is None:
        return not_available()
    try:
        query = opened.query(list(request.query_params.multi_items()))
    except ValueError:
        return RedirectResponse(opened.page_path, status_code=303, headers=NO_STORE)
    spec, words = opened.spec, opened.words
    # A filter that cannot be applied shows no records, numbers, file or bulk
    # action: anything else would read as the filtered list.
    dropped = opened.dropped(list(request.query_params.multi_items()))
    effective = opened.columns()
    asked = {key for key, _ in request.query_params.multi_items()}
    if not asked & {"sort", "dir"}:
        # No order asked: the person's own choice, else the list's declared first.
        query = _in_persons_order(opened, query, effective)
    columns = list_view.table_columns(effective, opened.catalogue)
    failed = False
    rows: tuple[list_view.RowView, ...] = ()
    total = 0
    try:
        if dropped:
            meta = PageMeta.from_query(query, 0)
        else:
            total = int(spec.reader.count(opened.ctx, query))
            meta = PageMeta.from_query(query, total)
            if meta.page != query.page:
                return RedirectResponse(
                    query.url(opened.page_path, page=meta.page),
                    status_code=303,
                    headers=NO_STORE,
                )
            rows = list_view.with_back(
                list_view.rows_view(
                    _linked(
                        request,
                        db,
                        tenant,
                        party,
                        with_names(
                            opened, opened.ctx, spec.reader.page(opened.ctx, query)
                        ),
                    ),
                    columns,
                    _display(request),
                ),
                query.url("").lstrip("?"),
            )
    except Exception:
        _log.warning("list %s unavailable", spec.code, exc_info=True)
        failed = True
        meta = PageMeta.from_query(query, 0)
    label = opened.label
    base_url = opened.page_path
    form = list_view.filter_definition(
        spec,
        opened.ctx,
        opened.definition,
        label,
        search_label=words.mine("search"),
        apply_label=words.mine("apply"),
        clear_label=words.mine("clear"),
        record_names=_record_names(opened, query),
        chosen=dict(query.filters),
        choices_url=opened.links.choices,
    )
    view = list_view.without_search_box(
        spec,
        opened.ctx,
        form.bind(
            base_url=base_url,
            query=query,
            page_sizes=tuple(opened.catalogue.page_sizes),
        ),
    )
    tabs = (
        []
        if dropped
        else list_view.tabs_for(
            spec,
            query,
            opened.definition,
            base_url,
            label,
            lambda q: _count(opened, q),
            count_all=lambda q, sets: _counts(opened, q, sets),
            holds=opened.holds,
        )
    )
    own = own_ids_for(party)
    row_ids = [r.id for r in rows]
    select_all = query.extra_value(SELECT) == SELECT_ALL
    can_bulk = not dropped and any(
        opened.holds(a.permission) for a in spec.bulk_actions()
    )
    # The export route asks for the workspace's right too, so no button for
    # somebody it would turn away.
    may_export = (
        not dropped
        and spec.export_permission is not None
        and opened.holds(spec.export_permission)
        and opened.holds(ACCESS)
    )
    # A list declared from data takes its file as CSV or Excel, of all that
    # matches or of the chosen rows.
    files = may_export and hasattr(spec.reader, "export")
    selection = (
        SelectionView(
            "bulk-form",
            total,
            "all" if select_all and total else "none",
            frozenset(),
            all_href=query.url(base_url, page=1, extras={SELECT: SELECT_ALL}),
            clear_href=query.url(base_url, extras={SELECT: None}),
        )
        if can_bulk or files
        else None
    )
    back_text = query.with_extras({PEEK: None, SELECT: None}).url("").lstrip("?")
    memo: dict = {}

    def confirm_of(r: Any) -> Callable[[Any], str]:
        return lambda a: opened.links.confirm(
            a.code, r.id, r.record.get("version"), back_text
        )

    def form_of(r: Any) -> Callable[[Any], str]:
        return lambda a: opened.links.form(a.code, r.id, r.record.get("version"))

    row_actions = {
        r.id: list_view.action_views(
            spec,
            r.record,
            holds=opened.holds,
            label=label,
            url=confirm_of(r),
            ctx=opened.ctx,
            memo=memo,
            form_url=form_of(r),
        )
        for r in rows
    }
    bulk_actions = list_view.action_views(
        spec,
        None,
        holds=opened.holds,
        label=label,
        url=lambda a: opened.links.bulk_preview(),
        bulk_only=True,
    )
    panel = columns_panel(
        _panel_catalogue(opened, label),
        [c["key"] for c in columns],
        action=opened.links.columns(),
        csrf_token=getattr(request.state, "csrf_token", ""),
        preserved=[(k, v) for k, v in query.params() if k not in ("page", "per_page")],
        page_sizes=tuple(opened.catalogue.page_sizes),
        page_size=query.per_page or effective.page_size,
    )
    plain = query.with_extras({PEEK: None, SELECT: None, VIEW: None})
    chosen = query.extra_value(VIEW)
    layout = chosen if chosen in VIEWS else "auto"
    switch = {
        "table_href": query.url(base_url, extras={VIEW: "table"}),
        "cards_href": query.url(base_url, extras={VIEW: "cards"}),
        "current": layout if chosen in VIEWS else "auto",
    }
    peek = None if dropped else _peek(opened, query, columns)
    # imported here: the board draws with what a record page draws with
    from dotmac_staff_workspace.board import board, moving

    boards = not dropped and moving(spec.code)
    stages = None
    if boards and chosen == BOARD:
        stages = board(opened, rows, query.url(base_url))
    manages = opened.holds(saved_views.MANAGE)
    views = saved_views.shown(
        opened.db,
        opened.tenant.id,
        opened.party.id,
        spec.columns,
        manages=manages,
    )
    page_context = {
        "stages": stages,
        "views": [
            {
                **view,
                "href": f"{base_url}?{view['query']}" if view["query"] else base_url,
                "removable": manages or not view["role"],
            }
            for view in views
        ],
        "views_url": opened.links.views(),
        "view_roles": (
            saved_views.roles(opened.db, opened.tenant.id) if manages else []
        ),
        "board_link": (
            {
                "label": words.mine("table" if stages else "board"),
                "href": query.url(
                    base_url, extras={VIEW: "table" if stages else BOARD}
                ),
                "variant": "secondary",
            }
            if boards
            else None
        ),
        "list_code": spec.code,
        "words": {
            **words.mapping(),
            **(
                {"empty_message": label(spec.empty_message)}
                if spec.empty_message is not None
                else {}
            ),
        },
        "title": label(spec.title),
        "count_label": opened.definition.count_label(total),
        "query": query,
        "base_url": base_url,
        "view": view,
        "tabs": tabs,
        "cards": [] if dropped else _cards(opened, query, label),
        "columns": columns,
        "rows": rows,
        "row_ids": row_ids,
        "row_actions": row_actions,
        "bulk_actions": bulk_actions,
        "selection": selection,
        "layout": layout,
        "switch": switch,
        "meta": meta,
        "failed": failed,
        "filtered": dropped or bool(query.filters or query.search),
        "dropped": dropped,
        "panel": panel,
        "create_actions": _create_actions(opened),
        "planning_links": _planning_links(request, opened, label),
        "export_url": opened.links.export(plain) if may_export and not files else "",
        "export_menu": (
            [
                {"label": words.mine(f"export_{kind}"), "href": href}
                for kind, href in opened.links.export_files(plain)
            ]
            if files
            else []
        ),
        "export_chosen_url": opened.links.export_chosen() if files else "",
        "peek_hrefs": {
            r.id: query.url(base_url, extras={PEEK: r.record.get("peek") or r.id})
            for r in rows
        },
        "clear_url": base_url,
        "retry_url": query.url(base_url),
        "bulk_url": opened.links.bulk_preview(),
        "page_sizes": tuple(opened.catalogue.page_sizes),
        "peek": peek,
        "own_ids": own,
        "query_text": plain.url("").lstrip("?"),
        "select_all": select_all and bool(total),
        "refresh_id": "list-" + spec.code.replace(".", "-"),
        "retry_href": "" if dropped else query.url(base_url),
    }
    page_context |= titled(request, label(spec.title))
    if peek is not None and request.headers.get("HX-Request"):
        return render_page(request, "_list_peek.html", page_context)
    return render_page(request, "list.html", page_context)


def _planning_links(
    request: Request, opened: Opened, label: Any
) -> list[dict[str, str]]:
    """The planning pages of this list's records that the person may read."""
    registry = getattr(request.app.state, "module_registry", None)
    if registry is None:
        return []
    links = []
    for owner, page in planning_of(registry.enabled_order(), opened.spec.code):
        if not opened.holds(page.read):
            continue
        found = SimpleNamespace(code=f"page:{page.code}", route=page.route)
        try:
            href = list_page_path(request, found, owner)  # type: ignore[arg-type]
        except LookupError:  # not mounted here
            continue
        links.append({"label": label(page.title), "href": href, "variant": "secondary"})
    return links


def _record_names(opened: Opened, query: ListQuery) -> dict[str, tuple[str, str]]:
    """For each record filter that is set: its value and the record's name (only
    when the viewer may read that record), so a chip says who, not an id."""
    registry = getattr(opened.request.app.state, "record_registry", None)
    out: dict[str, tuple[str, str]] = {}
    if not registry:
        return out
    wanted = {f.key: f.record for f in opened.spec.filters if f.record}
    for key, value in query.filters:
        kind = wanted.get(key)
        if kind is None:
            continue
        try:
            ref = registry.ref(opened.ctx, kind, value)
        except Exception:
            ref = None
        if ref is not None and ref.label:
            out[key] = (value, ref.label)
    return out


def _create_actions(opened: Opened) -> list[dict[str, str]]:
    """The head buttons that make something: the assembly's, then the list's own
    declared ``on="list"`` actions, each only for who may use it."""
    return _assembly_actions(opened) + _declared_actions(opened)


def may_open(opened: Opened, action: Any) -> bool:
    """The one question the button, the form page and the press ask of a declared
    action: its right, and its own ``when``."""
    return opened.holds(action.permission) and (
        action.when is None or action.when(opened.ctx)
    )


def _declared_actions(opened: Opened) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for action in opened.spec.actions:
        if action.on != "list" or not may_open(opened, action):
            continue
        try:  # no button where the form itself would answer "not available"
            asked_fields(opened.ctx, action)
        except ActionNotFound:
            continue
        out.append(
            {
                "label": opened.label(action.label),
                "href": opened.links.form(action.code),
                "variant": "secondary" if out else "primary",
            }
        )
    return out


def _assembly_actions(opened: Opened) -> list[dict[str, str]]:
    """The assembly's buttons for this list that this person may use."""
    installed = getattr(opened.request.app.state, "staff_workspace", None)
    if installed is None:
        return []
    context = getattr(opened.request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""
    out: list[dict[str, str]] = []
    for action in installed.config.list_actions:
        if action.list_code != opened.spec.code or not opened.holds(action.permission):
            continue
        name = (
            qualified_route_name(facet, opened.owner, "staff", action.route)
            if facet
            else action.route
        )
        try:
            href = str(opened.request.url_for(name).path)
        except Exception:  # a route that is not mounted offers no button
            _log.warning("list action route %s is not mounted", name, exc_info=True)
            continue
        out.append(
            {
                "label": opened.label(action.label),
                "href": href,
                "variant": "primary",
            }
        )
    return out


def _display(request: Request) -> Any:
    """The tenant's date display for this request (its zone and format)."""
    from dotmac_kernel.display import default_display

    return getattr(request.state, "display", None) or default_display()


def _in_persons_order(opened: Opened, query: ListQuery, effective: Any) -> ListQuery:
    sortable = opened.definition.sortable_keys
    sort = effective.sort if effective.sort in sortable else None
    return opened.definition.build_query(
        search=query.search,
        filters=dict(query.filters),
        sort_by=sort,
        sort_dir=effective.direction,
        page=query.page,
        per_page=query.per_page,
        extras={
            PEEK: query.extra_value(PEEK),
            SELECT: query.extra_value(SELECT),
            VIEW: query.extra_value(VIEW),
            TAB: query.extra_value(TAB),
        },
    )


def _panel_catalogue(
    opened: Opened, label: Callable[[Any], str]
) -> list[dict[str, Any]]:
    return [
        {
            "key": c.key,
            "label": label(c.label),
            "required": c.required,
            "kind": c.kind,
        }
        for c in opened.catalogue.columns
        if c.permission is None or opened.holds(c.permission)
    ]


def _peek(opened: Opened, query: ListQuery, columns: list[dict[str, Any]]):
    record_id = query.extra_value(PEEK)
    if not record_id:
        return None
    try:
        record = opened.spec.reader.records(opened.ctx, [record_id]).get(record_id)
    except Exception:
        _log.warning("list %s preview unavailable", opened.spec.code, exc_info=True)
        return None
    if record is None:
        return None
    record = with_names(opened, opened.ctx, [record])[0]
    label = opened.label
    return {
        "id": record_id,
        "title": list_view.record_label(record, columns, record_id),
        "facts": list_view.facts_view(
            record, opened.catalogue, opened.holds, label, _display(opened.request)
        ),
        "href": safe_next_url(record.get("href"), default=""),
        "actions": list_view.action_views(
            opened.spec,
            record,
            ctx=opened.ctx,
            holds=opened.holds,
            label=label,
            url=lambda a: opened.links.confirm(
                a.code, record_id, record.get("version")
            ),
            form_url=lambda a: opened.links.form(
                a.code, record_id, record.get("version")
            ),
        ),
        "close_url": query.url(opened.page_path, extras={PEEK: None}),
    }


def list_page_handler(
    request: Request, code: str, db: Session, tenant: Tenant, party: Party
):
    """How a list page is drawn: the handler the app installs once
    (``ProductAssemblySpec.list_page_handler``) and the kernel's ``list_slot``
    route of every module calls with the session, tenant and person it resolved.
    A module declares the list and its slot; it writes no list handler."""
    return draw_list(request, db, tenant, party, code)


def row_page_path(
    request: Request, owner: str, route: str, parameter: str, row_id: str
) -> str:
    """The page of the list's module (``owner``) for one row: the id in the path
    where the route takes it there, else in the query."""
    name = _module_page(request, owner, route)
    try:
        return str(request.url_for(name, **{parameter: row_id}).path)
    except NoMatchFound:
        return f"{request.url_for(name).path}?{urlencode({parameter: row_id})}"


def record_path(request: Request, kind: str, record_id: str) -> str:
    """The page of a record, from the slot that serves its kind. Built as the
    list pages' addresses are, so an attached app keeps its prefix."""
    from dotmac_kernel.effective_routes import iter_effective_routes
    from dotmac_kernel.records import RECORD_SLOT_ATTR

    for route in iter_effective_routes(request.app.routes):
        endpoint = getattr(route.original, "endpoint", None)
        if getattr(endpoint, RECORD_SLOT_ATTR, None) == kind:
            key = quote(record_id, safe="")
            if not isinstance(route.name, str):
                return ""
            return str(request.url_for(route.name, record_id=key).path)
    return ""


def with_names(
    opened: Opened, ctx: ListContext, rows: Sequence[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """``rows`` of ``opened``, each saying under ``_named`` the page of every
    optional record whose kept name it shows: only where that module is on and
    this person may open the list and sees the record."""
    rows = list(rows)
    found = kept_references(ctx, opened.spec.code, [str(row["id"]) for row in rows])
    named: dict[str, dict[str, str]] = {}
    for column, (data_code, stored) in found.items():
        if not stored:
            continue
        target = open_list(
            opened.request, opened.db, opened.tenant, opened.party, data_code
        )
        item = resource_of(data_code)
        if target is None or item is None:
            continue
        seen = target.spec.reader.records(target.ctx, sorted(set(stored.values())))
        for row_id, record_id in stored.items():
            if record_id not in seen:
                continue
            href = record_path(opened.request, item.record.kind, record_id)
            if href:
                named.setdefault(row_id, {})[column] = href
    if (page := opened.spec.row_page) is not None and opened.catalogue.columns:
        route, parameter = page
        first = opened.catalogue.columns[0].key
        for row in rows:
            row_id = str(row["id"])
            href = row_page_path(opened.request, opened.owner, route, parameter, row_id)
            named.setdefault(row_id, {})[first] = href
    pictured = _pictures(opened, ctx, rows, found)
    return [
        {
            **row,
            **({"_named": named[key]} if key in named else {}),
            **({"_pictured": pictured[key]} if key in pictured else {}),
        }
        for row, key in ((row, str(row["id"])) for row in rows)
    ]


def _pictures(
    opened: Opened,
    ctx: ListContext,
    rows: list[Mapping[str, Any]],
    found: Mapping[str, tuple[str, dict[str, str]]],
) -> dict[str, dict[str, str]]:
    """By row and column, the picture beside a staff person's name: the rows'
    own where they are staff, and a kept name of a staff record."""
    out: dict[str, dict[str, str]] = {}
    item = resource_of(opened.spec.code)
    if item is not None and is_staff_person(item.model) and opened.catalogue.columns:
        first = opened.catalogue.columns[0].key
        ids = [str(row["id"]) for row in rows]
        for row_id, (address, _) in pictures_of(
            opened.request, opened.db, ctx.tenant_id, item.model, ids
        ).items():
            out.setdefault(row_id, {})[first] = address
    for column, (data_code, stored) in found.items():
        linked = resource_of(data_code)
        if linked is None or not is_staff_person(linked.model):
            continue
        given = pictures_of(
            opened.request,
            opened.db,
            ctx.tenant_id,
            linked.model,
            sorted(set(stored.values())),
        )
        for row_id, record_id in stored.items():
            if record_id in given:
                out.setdefault(row_id, {})[column] = given[record_id][0]
    return out
