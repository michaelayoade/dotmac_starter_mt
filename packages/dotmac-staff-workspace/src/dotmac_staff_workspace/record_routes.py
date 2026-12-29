"""One declared record, drawn as a page and as a preview.

A module declares WHAT a record is (``RecordSpec``: facts, history, relations,
actions); this module draws it. The page and the Quick View preview are built by
the same functions from the same declaration, so they cannot disagree: the
preview is the page's priority-1 facts, the badges and a count and a link for
each relation; the page adds every fact, the shortcuts, the create button, the
actions, the history and the panels.

Every answer for a record that is missing, another tenant's or not allowed is
the same plain 404. A relation the viewer may not read is absent: no count, no
label, no hint. A count that cannot be read says "Unavailable", never zero.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

from dotmac_kernel.datasets import OTHERS
from dotmac_kernel.doctype import never_outward
from dotmac_kernel.doctype_resource import (
    blocks_of,
    file_audiences,
    files_are_kept,
    people_to_mention,
    resource_of,
    staff_files_open,
)
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import ActionRefused, ListContext, rights_of
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.person_picture import (
    is_staff_person,
    person_picture_road,
    pictures_of,
)
from dotmac_kernel.record_actions import Offer, offers
from dotmac_kernel.record_comments import record_comments_road
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_own_fields import own_fields, own_fields_road
from dotmac_kernel.records import (
    ANY_KIND,
    EntriesSection,
    EntryLink,
    FactsSection,
    RecordRef,
    RecordRegistry,
    RecordSpec,
    relation_filters,
)
from dotmac_kernel.web_surfaces import qualified_route_name
from dotmac_kernel.wording import ColumnCatalogueSpec
from dotmac_ui.entities import EntityRef
from dotmac_ui.previews import MAX_FACTS, Fact, RecordPreview
from dotmac_ui.relations import MAX_RELATION_RECORDS, Relation
from dotmac_ui.values import StateValue, StatusView
from fastapi import Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.routing import NoMatchFound

from dotmac_staff_workspace import list_view
from dotmac_staff_workspace.list_routes import (
    OWNER,
    Opened,
    _count,
    _display,
    back_to,
    open_list,
    record_path,
    render_page,
    with_names,
)
from dotmac_staff_workspace.record_parts import (
    line_sections,
    other_work_panel,
    secret_facts,
)
from dotmac_staff_workspace.web import NO_STORE, not_available

_log = logging.getLogger(__name__)

__all__ = ["declared_preview", "is_declared", "record_page_handler"]

#: How many lines of a history one page shows is the section's ``page_size``.
#: The Quick View stays a glance: the first few form actions, in declared order.
MAX_PREVIEW_ACTIONS = 3
_PAGE_SUFFIX = "_page"


def is_declared(request: Request, kind: str) -> bool:
    registry: RecordRegistry | None = getattr(
        request.app.state, "record_registry", None
    )
    return bool(registry) and kind in registry.kinds()  # type: ignore[union-attr]


@dataclass(frozen=True, slots=True)
class _Open:
    registry: RecordRegistry
    spec: RecordSpec
    opened: Opened
    ctx: ListContext
    facts: ColumnCatalogueSpec


def _plain(value: Any) -> Any:
    return value.get("label", "") if isinstance(value, Mapping) else value


def _extra_codes(
    request: Request, registry: RecordRegistry, spec: RecordSpec, facts: Any
) -> set[str]:
    codes: set[str] = set(registry.read_permissions().values())
    codes.update(c.permission for c in facts.columns if c.permission)
    codes.update(s.read for s in spec.sections if s.read)
    lists = getattr(request.app.state, "list_registry", None)
    for rel in registry.relations():
        if rel.of != spec.kind or lists is None:
            continue
        try:
            target = lists.get(rel.list_code)
        except KeyError:
            continue
        codes.add(target.read)
        if rel.create:
            codes.update(
                code
                for a in target.actions
                if a.code == rel.create
                for code in rights_of(a.permission)
            )
    return codes


def _open_record(
    request: Request, db: Session, tenant: Tenant, party: Party, kind: str
) -> _Open | None:
    registry: RecordRegistry | None = getattr(
        request.app.state, "record_registry", None
    )
    wording = getattr(request.app.state, "wording_registry", None)
    if not registry or wording is None or kind not in registry.kinds():
        return None
    spec = registry.get(kind)
    opened = open_list(request, db, tenant, party, spec.list_code)
    if opened is None:
        return None
    try:
        facts = wording.catalogue_map()[spec.facts][1]
    except KeyError:
        return None
    wanted = _extra_codes(request, registry, spec, facts)
    ctx = replace(
        opened.ctx,
        permissions=opened.ctx.permissions
        | frozenset(c for c in wanted if opened.holds(c)),
    )
    return _Open(registry, spec, opened, ctx, facts)


def _facts_for(
    built: _Open,
    catalogue: ColumnCatalogueSpec,
    row: Mapping[str, Any],
    request: Request,
    *,
    preview: bool,
    skip: frozenset[str],
) -> list[dict[str, Any]]:
    """The facts the viewer may see, in the declared order. The preview keeps the
    priority-1 columns, at most ``MAX_FACTS``."""
    columns = [
        c
        for c in catalogue.columns
        if c.key not in skip
        and c.default
        and (c.permission is None or built.opened.holds(c.permission))
        and (not preview or c.priority == 1)
    ]
    if preview:
        columns = columns[:MAX_FACTS]
    if not columns:  # a record may have nothing to show beside its title
        return []
    subset = replace(catalogue, columns=tuple(columns), default_sort=None)
    keep = {c.key for c in columns if c.kind in ("status", "record_link")} | {"_named"}
    plain = {k: v if k in keep else _plain(v) for k, v in row.items()}
    return list_view.facts_view(
        plain, subset, built.opened.holds, built.opened.label, _display(request)
    )


def _block_panels(
    built: _Open, row: Mapping[str, Any], request: Request
) -> tuple[list[dict[str, Any]], frozenset[str]]:
    """Another module's added fields, one panel a module, and the fact keys that
    are theirs."""
    item = resource_of(built.spec.list_code)
    panels: list[dict[str, Any]] = []
    taken: set[str] = set()
    for block in blocks_of(item) if item else ():
        keys = {f.column.name for f in block.added.fields}
        taken |= keys
        kind = block.model.__kind__
        if not (built.opened.holds(kind.read) and built.opened.holds(block.owner)):
            continue
        own = replace(
            built.facts,
            columns=tuple(
                replace(c, default=True) for c in built.facts.columns if c.key in keys
            ),
        )
        facts = _facts_for(built, own, row, request, preview=False, skip=frozenset())
        if facts:
            panels.append({"title": kind.name, "facts": facts})
    return panels, frozenset(taken)


def _own_panels(built: _Open, record_id: str) -> list[dict[str, Any]]:
    """The organisation's own fields, one panel a section: the record was found
    for this person, who therefore reads it."""
    item = resource_of(built.spec.list_code)
    mine = own_fields(built.ctx, item)
    road = own_fields_road()
    if item is None or road is None or not mine:
        return []
    try:
        key = UUID(record_id)
    except ValueError:
        return []
    values = road.read(built.ctx, item.code, key)
    sections: dict[str, list[dict[str, str]]] = {}
    for own in mine:
        sections.setdefault(own.section or "Further fields", []).extend(
            {"label": heading, "text": words or "—"}
            for heading, words in own.shown(values.get(own.name, ""))
        )
    return [{"title": title, "facts": facts} for title, facts in sections.items()]


def _title(built: _Open, row: Mapping[str, Any], fallback: str) -> str:
    value = _plain(row.get(built.spec.title))
    return str(value) if value not in (None, "") else fallback


def _badges(built: _Open, row: Mapping[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for key in built.spec.badges:
        value = row.get(key)
        if isinstance(value, Mapping) and value.get("label"):
            tone = str(value.get("tone", "neutral"))
            out.append({"label": str(value["label"]), "tone": tone})
        elif value not in (None, ""):
            out.append({"label": str(value), "tone": "neutral"})
    return out


def _relations(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    built: _Open,
    record_id: str,
    *,
    full: bool,
    page_path: str,
) -> list[dict[str, Any]]:
    """The relations the viewer may see: a count and a link, and on the page the
    newest few rows of the other list (the columns the relation declares) and
    the create button. The count, the rows and the link are one query
    (``relation_filters``), so they cannot disagree."""
    out: list[dict[str, Any]] = []
    for rel in built.registry.visible_relations(built.ctx, built.spec.kind):
        target = open_list(request, db, tenant, party, rel.list_code)
        if target is None:
            continue  # not installed or not allowed: absent, no hint
        owner = built.registry.relation_owner(built.spec.kind, rel.key)
        filters = relation_filters(rel, record_id)
        try:
            query = target.query(list(filters.items()))
        except ValueError:
            continue
        if dict(query.filters) != filters:
            continue  # the target list refused a filter: nothing is drawn
        count = _count(target, query)
        entry: dict[str, Any] = {
            "key": rel.key,
            "label": target.words.text(rel.label, owner),
            "count": count,
            "href": query.url(target.page_path),
            "heads": [],
            "rows": [],
            "create": None,
        }
        if full:
            if count:
                entry["heads"], entry["rows"] = _rows(request, target, filters, rel)
            action = next(
                (
                    a
                    for a in target.spec.actions
                    if rel.create and a.code == rel.create and a.on == "list"
                ),
                None,
            )
            if action is not None and target.holds(action.permission):
                entry["create"] = {
                    "label": target.label(action.label),
                    "href": target.links.form(
                        action.code, **{rel.filter: record_id, "next": page_path}
                    ),
                }
        out.append(entry)
    return out


def _as_relation(entry: Mapping[str, Any]) -> Relation:
    count = entry["count"]
    return Relation(
        key=entry["key"],
        label=entry["label"],
        count=(
            StateValue.present(count) if count is not None else StateValue.unavailable()
        ),
        href=entry["href"],
        records=(),
    )


def _rows(
    request: Request, target: Opened, filters: Mapping[str, str], rel: Any
) -> tuple[list[str], list[tuple[Any, ...]]]:
    """The newest few rows of the target list under the link's own filters, in
    the list's default order, with the columns the relation declares (else the
    list's link column)."""
    by_key = {c.key: c for c in target.catalogue.columns}
    shown = [
        by_key[k]
        for k in rel.columns
        if k in by_key
        and ((right := by_key[k].permission) is None or target.holds(right))
    ]
    if not shown:
        link = next(
            (c for c in target.catalogue.columns if c.kind == "record_link"), None
        )
        shown = [link] if link is not None else []
    if not shown:
        return [], []
    try:
        query = target.definition.build_query(
            search=None, filters=filters, per_page=_small_page(target)
        )
        rows = with_names(
            target,
            target.ctx,
            list(target.spec.reader.page(target.ctx, query))[:MAX_RELATION_RECORDS],
        )
        view = list_view.rows_view(
            rows,
            [{"key": c.key, "kind": c.kind, "label": c.label} for c in shown],
            _display(request),
        )
    except Exception:
        _log.warning("relation rows unavailable", exc_info=True)
        return [], []
    return [target.label(c.label) for c in shown], [_link_first(r.cells) for r in view]


def _cells(
    request: Request, rows: list[Mapping[str, Any]], columns: list[Any]
) -> list[tuple[Any, ...]]:
    view = list_view.rows_view(
        rows,
        [{"key": c.key, "kind": c.kind, "label": c.label} for c in columns],
        _display(request),
    )
    return [_link_first(r.cells) for r in view]


def _link_first(cells: tuple[Any, ...]) -> tuple[Any, ...]:
    """One link to the record per row: the first link column keeps it, a later one
    (the title beside the number) is plain text, as on the lists."""
    from dataclasses import replace

    seen = False
    out = []
    for cell in cells:
        if cell.kind == "record_link":
            if seen:
                cell = replace(cell, kind="text", href="")
            seen = True
        out.append(cell)
    return tuple(out)


def _small_page(target: Opened) -> int:
    sizes = sorted(target.catalogue.page_sizes)
    return next((n for n in sizes if n >= MAX_RELATION_RECORDS), sizes[-1])


def _with(address: str, **pairs: str) -> str:
    extra = urlencode({k: v for k, v in pairs.items() if v})
    if not extra:
        return address
    return f"{address}{'&' if '?' in address else '?'}{extra}"


def _offers(built: _Open, record_id: str) -> Mapping[str, Offer] | None:
    """Why each step of the record can or can't be done now; ``None``: no steps."""
    item = resource_of(built.spec.list_code)
    if item is None or not item.steps:
        return None
    found = offers(built.ctx, item.model, UUID(record_id))
    return {offer.code: offer for offer in found}


def _blocked(built: _Open, record_id: str) -> list[dict[str, str]]:
    """The steps this person may do but not now, each with why. A step they never
    may do is not named at all."""
    item = resource_of(built.spec.list_code)
    found = _offers(built, record_id)
    if item is None or found is None:
        return []
    out = []
    for step in item.steps:
        offer = found.get(step.code)
        if offer and offer.why_not and built.opened.holds(step.right):
            label = built.opened.label(built.opened.spec.action(step.code).label)
            out.append({"label": label, "why": offer.why_not})
    return out


def _action_links(
    built: _Open, row: Mapping[str, Any], record_id: str, page_path: str
) -> list[dict[str, Any]]:
    """Each action the viewer may use on this record, as a link to its own page
    (a confirmation, or a form when the action has fields)."""
    opened = built.opened
    views = list_view.action_views(
        built.opened.spec,
        row,
        holds=opened.holds,
        label=opened.label,
        url=lambda a: "",
        ctx=built.ctx,
    )
    out: list[dict[str, Any]] = []
    steps = _offers(built, record_id)
    item = resource_of(built.spec.list_code)
    step_codes = {step.code for step in item.steps} if item else set()
    in_sections = {
        code
        for section in built.spec.sections
        if isinstance(section, EntriesSection)
        for code in section.add or ()
    }
    for view, action in zip(
        views, [a for a in opened.spec.actions if a.row], strict=True
    ):
        if not view["allowed"] or action.on != "record":
            continue
        if steps is not None and action.code in step_codes:
            offer = steps.get(action.code)
            if offer is None or offer.why_not:  # named in `_blocked`, or not wired
                continue
        elif not view["applies"]:
            continue
        if action.code in in_sections:
            continue  # drawn in its section's head, never in the record's
        version = row.get("version")
        if action.fields:
            href = opened.links.form(action.code, record_id, version, next=page_path)
        else:
            href = _with(
                opened.links.confirm(action.code, record_id, version), next=page_path
            )
        out.append(
            {
                "label": view["label"],
                "href": href,
                "variant": "primary" if view["tone"] == "positive" else "secondary",
                "tone": view["tone"],
                "more": action.more,
            }
        )
    return out


def _add_tool(
    built: _Open,
    section: EntriesSection,
    row: Mapping[str, Any],
    record_id: str,
    page_path: str,
) -> list[dict[str, str]]:
    """The buttons in the head of an entries section that add to it (a reply, an
    internal note): the form of each record action the section names, only for a
    viewer who may use it."""
    opened = built.opened
    tools: list[dict[str, str]] = []
    for code in section.add or ():
        action = next(
            (a for a in opened.spec.actions if a.code == code and a.on == "record"),
            None,
        )
        if action is None or not opened.holds(action.permission):
            continue
        if action.drawn_for is not None and not action.drawn_for(row):
            continue
        if not action.applies(row):
            continue
        href = opened.links.form(
            action.code, record_id, row.get("version"), next=page_path
        )
        tools.append(
            {
                "label": opened.label(action.label),
                "href": href,
                "variant": "secondary" if tools else "primary",
            }
        )
    return tools


def _entry_href(request: Request, built: _Open, link: EntryLink | None) -> str:
    """The address of a line's link, or "" where this viewer is given none."""
    if link is None:
        return ""
    if link.kind:
        if not built.registry.may_read(built.ctx, link.kind):
            return ""
        return record_path(request, link.kind, link.id)
    if not built.ctx.can(link.read):
        return ""
    module, surface, name = link.route.split(":")
    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""
    if facet:
        name = qualified_route_name(facet, module, surface, name)
    try:
        return str(request.url_for(name, **link.params).path)
    except NoMatchFound:
        return ""


def _entries(
    request: Request, built: _Open, section: EntriesSection, record_id: str
) -> dict[str, Any] | None:
    if section.read and not built.ctx.can(section.read):
        return None
    param = section.key + _PAGE_SUFFIX
    try:
        page = max(1, int(request.query_params.get(param, "1")))
    except ValueError:
        page = 1
    size = section.page_size
    try:
        found = list(
            section.loader(
                built.ctx, record_id, limit=size + 1, offset=(page - 1) * size
            )
        )
    except Exception:
        _log.warning("section %s unavailable", section.key, exc_info=True)
        return {
            "key": section.key,
            "failed": True,
            "entries": [],
            "older": "",
            "newer": "",
        }
    display = _display(request)
    shown = found[:size]
    base = request.url.path
    return {
        "key": section.key,
        "failed": False,
        "entries": [
            {
                "who": e.who,
                "when": list_view._date_text(e.when, display),
                "text": e.text,
                "badge": e.badge,
                "tone": e.tone,
                "href": _entry_href(request, built, e.link),
            }
            for e in shown
        ],
        "older": f"{base}?{param}={page + 1}" if len(found) > size else "",
        "newer": (f"{base}?{param}={page - 1}" if page > 1 else "") if page > 1 else "",
    }


def _panel(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    built: _Open,
    row: Mapping[str, Any],
    kind: str,
) -> dict[str, Any] | None:
    """A linked record's preview facts, drawn in place. The id comes from the
    loaded record as a ``RecordRef`` under the panel's kind; the panel is built
    through THAT record's own loader and permission, so a viewer who may not read
    it sees no panel at all."""
    ref = row.get(kind)
    if not isinstance(ref, RecordRef) or ref.kind != kind:
        return None
    other = _open_record(request, db, tenant, party, kind)
    if other is None:
        return None
    shown = other.registry.visible_ref(other.ctx, ref)
    if shown is None:
        return None
    loaded = other.registry.load(other.ctx, kind, shown.id)
    if loaded is None:
        return None
    return {
        "title": other.opened.label(other.spec.name),
        "name": _title(other, loaded, shown.label),
        "facts": _facts_for(
            other,
            other.facts,
            loaded,
            request,
            preview=True,
            skip=frozenset({other.spec.title, *other.spec.badges}),
        ),
        "badges": _badges(other, loaded),
        "href": record_path(request, kind, shown.id),
    }


def _buttons(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    built: _Open,
    record_id: str,
    page_path: str,
) -> list[dict[str, Any]]:
    """Other modules' buttons: each only with its own right. One that cannot be
    built is left off the page, never a fault of the record."""
    out: list[dict[str, Any]] = []
    for owner, button in built.registry.buttons_for(built.spec.kind):
        try:
            href, label = "", ""
            if button.route:
                if not built.opened.holds(button.permission):
                    continue
                href = _module_path(request, owner, button.route)
                if href:
                    pairs = {**button.query, button.param: record_id}
                    if button.of == ANY_KIND:
                        pairs["list"] = built.spec.list_code
                    href = _with(href, **pairs)
                    label = built.opened.words.text(button.label, owner)
            else:
                target = open_list(request, db, tenant, party, button.list_code)
                if target is None:
                    continue
                action = target.spec.action(button.action)
                if not target.holds(action.permission):
                    continue
                href = target.links.form(
                    action.code, **{button.filter: record_id, "next": page_path}
                )
                label = target.words.text(button.label, owner)
            if not href:
                continue
            if button.when and not button.when(
                built.ctx, built.spec.list_code, record_id
            ):
                continue
        except Exception:
            _log.warning("record button %s unavailable", button.key, exc_info=True)
            continue
        out.append(
            {
                "label": label,
                "href": href,
                "variant": "secondary",
                "tone": "neutral",
                "more": False,
            }
        )
    return out


def _module_path(request: Request, owner: str, local: str) -> str:
    """The address of a module's page on the surface this request is on."""
    from dotmac_kernel.effective_routes import iter_effective_routes

    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""
    for route in iter_effective_routes(request.app.routes):
        parts = str(route.name).split(":")
        if len(parts) == 5 and parts[1:3] == [facet, owner] and parts[4] == local:
            return str(request.url_for(route.name).path)
    return ""


def _why_not(built: _Open, record_id: str) -> Response | None:
    """The module's one sentence to a person who is kept from this record for
    their own stake in it; nothing of the record."""
    item = resource_of(built.spec.list_code)
    if item is None or item.barred_why is None:
        return None
    try:
        said = item.barred_why(built.ctx, UUID(record_id))
    except ValueError:  # no record's id
        return None
    if said is None:
        return None
    return Response(
        built.opened.label(said),
        status_code=403,
        media_type="text/plain; charset=utf-8",
        headers=dict(NO_STORE),
    )


def _files_panel(
    request: Request, built: _Open, record_id: str, page_path: str
) -> dict[str, Any] | None:
    """The files staff added, where the kind takes them: add and remove only
    for who may change the record while its status takes files."""
    item = resource_of(built.spec.list_code)
    road = record_files_road()
    if item is None or road is None or road.staff_named is None:
        return None
    kind = item.model.__kind__
    takes = kind.files is not None or any(s.attaches for s in kind.shown)
    if not takes or not built.opened.holds(kind.read):
        return None
    ctx = replace(
        built.ctx,
        permissions=built.ctx.permissions
        | frozenset(c for c in (kind.read, kind.change) if built.opened.holds(c)),
    )
    try:
        staff_files_open(ctx, item, UUID(record_id), lock=False)
        may = True
    except (ActionNotFound, ActionRefused):
        may = False
    facet = getattr(request.state.surface_context, "facet", "")

    def path(local: str, **params: object) -> str:
        name = qualified_route_name(facet, OWNER, "staff", local) if facet else local
        found = str(request.url_for(name, **params).path)
        return _with(found, next=page_path)

    where = {"code": built.spec.list_code, "record_id": record_id}
    added = list(road.staff_named(ctx, item.code, UUID(record_id)))
    # past a point nothing is taken off: a wrong file is said to be replaced
    kept = files_are_kept(ctx, item, UUID(record_id))
    notes = (
        item.kept_files.notes(ctx, UUID(record_id))
        if item.kept_files is not None
        else {}
    )
    audiences = file_audiences(kind) if built.opened.holds(kind.change) else ()
    marks = (
        road.marks(ctx, item.code, UUID(record_id))
        if audiences and road.marks is not None
        else {}
    )
    lost = (
        road.not_here(ctx, item.code, UUID(record_id))
        if road.not_here is not None
        else {}
    )
    rows = []
    for file_id, label, staffs in added:
        others = [(one, said) for one, said, _ in added if one != file_id]
        may_replace = may and kept and file_id not in notes and others
        rows.append(
            {
                "name": label,
                "href": path("record_file_take", **where, file_id=file_id),
                "show": [
                    (audience, audience in marks[file_id])
                    for audience in audiences
                    if file_id in marks
                ],
                "show_url": path("record_file_show", **where, file_id=file_id)
                if file_id in marks
                else "",
                "remove": path("record_file_remove", **where, file_id=file_id)
                if may and staffs and not kept
                else "",
                "note": " ".join(
                    said for said in (notes.get(file_id), lost.get(file_id)) if said
                ),
                "replace": path("record_file_replace", **where, file_id=file_id)
                if may_replace
                else "",
                "others": others,
            }
        )
    return {"rows": rows, "add": path("record_file_add", **where) if may else ""}


def _party_names(built: _Open, ids: list[UUID]) -> Mapping[UUID, str]:
    if not ids:
        return {}
    found = built.ctx.db.execute(
        select(Party.id, Party.display_name).where(
            Party.tenant_id == built.ctx.tenant_id, Party.id.in_(ids)
        )
    )
    return {row.id: row.display_name for row in found}


def _comments(request: Request, built: _Open, record_id: str) -> dict[str, Any] | None:
    """The record's comments and, for who may change it, the forms."""
    road = record_comments_road()
    item = resource_of(built.spec.list_code)
    if road is None or item is None:
        return None
    kind = item.model.__kind__
    if not road.on(built.ctx, item.code):
        return None
    try:
        key = UUID(record_id)
    except ValueError:
        return None
    writes = built.opened.holds(kind.change)
    base = f"{request.url.path}/comments"
    shown = road.listed(built.ctx, item.code, key, "")
    names = _party_names(built, [c.written_by for c in shown])
    display = _display(request)
    return {
        "people": people_to_mention(built.ctx) if writes else [],
        "add": base if writes else "",
        "audiences": []
        if never_outward(kind.code)
        else sorted({s.audience for s in kind.shown} & OTHERS),
        "entries": [
            {
                "who": names.get(c.written_by, ""),
                "when": list_view._date_text(c.written_at, display),
                "text": c.body,
                "shown_to": c.audiences,
                "hide": f"{base}/{c.id}" if writes and c.audiences else "",
                "edited": c.edited,
                "url": f"{base}/{c.id}" if writes and c.own else "",
            }
            for c in shown
        ],
    }


def _picture(
    request: Request, built: _Open, item: Any, record_id: str, page_path: str
) -> dict[str, str] | None:
    """A staff person's own picture at the head of their record; who may take
    one away gets the button, never one to set it."""
    if item is None or not is_staff_person(item.model):
        return None
    found = pictures_of(
        request, built.ctx.db, built.ctx.tenant_id, item.model, [record_id]
    ).get(record_id)
    if found is None:
        return None
    address, party = found
    remove = ""
    road = person_picture_road()
    if road is not None and built.opened.holds("files.staff_photo.remove"):
        remove = road.address(request, "staff_photo_remove", party_id=party)
    return {"address": address, "remove": remove, "back": page_path}


def record_page_handler(
    request: Request,
    kind: str,
    record_id: str,
    db: Session,
    tenant: Tenant,
    party: Party,
) -> Response:
    """The page of one declared record (installed through
    ``ProductAssemblySpec.record_page_handler``)."""
    built = _open_record(request, db, tenant, party, kind)
    if built is None:
        return not_available()
    record_id = str(record_id)
    row = built.registry.load(built.ctx, kind, record_id)
    if row is None:
        return _why_not(built, record_id) or not_available()
    opened, spec = built.opened, built.spec
    declared = resource_of(spec.list_code)
    if declared is not None and declared.opened is not None:
        declared.opened(built.ctx, UUID(record_id))
    road = record_comments_road()
    if road is not None and declared is not None:
        road.seen(built.ctx, declared.code, UUID(record_id))
    back_url = back_to(opened, request)
    back_raw = (
        request.query_params.get("back", "") if back_url != opened.page_path else ""
    )
    page_path = _with(request.url.path, back=back_raw)
    words = opened.words
    title = _title(built, row, record_id)
    skip = frozenset({spec.title, spec.subtitle or spec.title, *spec.badges})
    added, taken = _block_panels(built, row, request)
    added += _own_panels(built, record_id)
    added += other_work_panel(opened, built.ctx, record_id)
    skip |= taken
    sections: list[dict[str, Any]] = []
    for section in sorted(spec.sections, key=lambda s: (s.position, s.key)):
        label = opened.label(section.label)
        if isinstance(section, EntriesSection):
            drawn = _entries(request, built, section, record_id)
            if drawn is not None:
                sections.append(
                    {
                        **drawn,
                        "title": label,
                        "kind": "entries",
                        "tools": _add_tool(built, section, row, record_id, page_path),
                    }
                )
        elif isinstance(section, FactsSection):
            if section.read and not built.ctx.can(section.read):
                continue
            try:
                catalogue = request.app.state.wording_registry.catalogue_map()[
                    section.catalogue
                ][1]
                values = section.loader(built.ctx, record_id)
            except Exception:
                _log.warning("section %s unavailable", section.key, exc_info=True)
                continue
            sections.append(
                {
                    "key": section.key,
                    "title": label,
                    "kind": "facts",
                    "facts": _facts_for(
                        built,
                        catalogue,
                        values,
                        request,
                        preview=False,
                        skip=frozenset(),
                    ),
                }
            )
    panels = [
        p
        for p in (
            _panel(request, db, tenant, party, built, row, k) for k in spec.all_panels()
        )
        if p
    ]
    links = _action_links(built, row, record_id, page_path)
    links += _buttons(request, db, tenant, party, built, record_id, page_path)
    context = {
        "title": title,
        "subtitle": str(_plain(row.get(spec.subtitle)) or "") if spec.subtitle else "",
        "badges": _badges(built, row),
        "back_url": back_url,
        "back_label": opened.label(opened.spec.title),
        "actions": [a for a in links if not a["more"]],
        "more": [a for a in links if a["more"]],
        "more_label": words.mine("page_more"),
        "facts": _facts_for(
            built,
            built.facts,
            with_names(opened, built.ctx, [row])[0],
            request,
            preview=False,
            skip=skip,
        ),
        "added": added,
        "secrets": secret_facts(opened, built.ctx, record_id, page_path),
        "lines": line_sections(
            request, opened, built.ctx, record_id, _cells, page_path
        ),
        "blocked": _blocked(built, record_id),
        "relations": _relation_panels(
            _relations(
                request,
                db,
                tenant,
                party,
                built,
                record_id,
                full=True,
                page_path=page_path,
            ),
            words,
        ),
        "panels": panels,
        "files": _files_panel(request, built, record_id, page_path),
        "comments": _comments(request, built, record_id),
        "sections": sections,
        "words": words.mapping(),
        "picture": _picture(request, built, declared, record_id, page_path),
    }
    surface = getattr(request.state, "surface_context", None)
    if getattr(surface, "page", None) is None:
        # Outside a declared page nobody has injected the page title.
        context["page_title"] = title
    return render_page(request, "record.html", context)


def declared_preview(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    kind: str,
    record_id: str,
) -> tuple[str, RecordPreview] | None:
    """The Quick View of a declared record: ``(page address, preview)``, or
    ``None`` (the one plain 404)."""
    built = _open_record(request, db, tenant, party, kind)
    if built is None:
        return None
    row = built.registry.load(built.ctx, kind, str(record_id))
    if row is None:
        return None
    href = record_path(request, kind, str(record_id))
    if not href:
        return None
    skip = frozenset({built.spec.title, *built.spec.badges})
    badges = _badges(built, row)
    status = StatusView(badges[0]["label"], badges[0]["tone"]) if badges else None
    facts = tuple(
        Fact(
            str(f["label"]),
            StateValue.present(f["text"]) if f.get("text") else _absent(f),
            "text",
        )
        for f in _facts_for(
            built,
            built.facts,
            with_names(built.opened, built.ctx, [row])[0],
            request,
            preview=True,
            skip=skip,
        )
    )
    relations = tuple(
        _as_relation(r)
        for r in _relations(
            request,
            db,
            tenant,
            party,
            built,
            str(record_id),
            full=False,
            page_path=href,
        )
    )
    preview = RecordPreview(
        ref=EntityRef(kind, str(record_id), _title(built, row, str(record_id))),
        status=status,
        facts=facts,
        relations=relations,
    )
    return href, preview


def _absent(fact: Mapping[str, Any]) -> StateValue:
    if fact.get("badge"):
        return StateValue.present(fact["badge"]["label"])
    if fact.get("link"):
        return StateValue.present(fact["link"]["label"])
    return StateValue.not_applicable()


def _relation_panels(entries: list[dict[str, Any]], words: Any) -> list[dict[str, Any]]:
    """The panel of each relation: its title, the head's links ("All 2" opens the
    filtered list, the create button) and the rows."""
    out: list[dict[str, Any]] = []
    for e in entries:
        tools = [
            {
                "label": (
                    f"{words.mine('record_all')} {e['count']}"
                    if e["count"] is not None
                    else words.mine("record_all")
                ),
                "href": e["href"],
            }
        ]
        if e["create"]:
            tools.append({**e["create"], "variant": "primary"})
        out.append({**e, "tools": tools})
    return out


def preview_actions(
    request: Request,
    db: Session,
    tenant: Tenant,
    party: Party,
    kind: str,
    record_id: str,
) -> list[dict[str, str]]:
    """What the Quick View offers beside "Open full record": the record's own
    actions that open a form (Edit) and each relation's create button, for a
    viewer who may use them."""
    built = _open_record(request, db, tenant, party, kind)
    if built is None:
        return []
    row = built.registry.load(built.ctx, kind, str(record_id))
    href = record_path(request, kind, str(record_id))
    if row is None or not href:
        return []
    out = [
        {"label": a["label"], "href": a["href"]}
        for a in _action_links(built, row, str(record_id), href)
        if "/form/" in a["href"]
    ][:MAX_PREVIEW_ACTIONS]
    for entry in _relations(
        request, db, tenant, party, built, str(record_id), full=True, page_path=href
    ):
        if entry["create"]:
            out.append(entry["create"])
    return out
