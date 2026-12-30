"""The portal's pages. They show what loaded definitions give an audience
(``kind(shown=...)``) and name no module.

Who is asking comes from the app's sign-in alone; which records are theirs, from
``datasets.install_accounts``. Neither is ever read from the address."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from functools import partial
from hashlib import sha256
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.action_preview import (
    PreviewAsked,
    PreviewRefused,
    asking,
    calculated,
    run_shown,
)
from dotmac_kernel.audit_record import as_signed_in
from dotmac_kernel.branding import load_branding
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, REPEAT, Key
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_export import kernel_export_road
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import (
    OTHERS,
    OWN,
    DatasetQuery,
    FiguringReader,
    GuardedReader,
    Use,
    Viewer,
)
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.display import DisplaySettings, company_day, load_display
from dotmac_kernel.display import said as said_value
from dotmac_kernel.doctype import AREAS, FileAnswer, field_of, optional_references
from dotmac_kernel.doctype_resource import (
    Resource,
    answer_form,
    asked_form,
    audience_rights,
    change_own,
    chosen_answers,
    create_own,
    do_own,
    for_own_record,
    give_secret,
    linked_actions,
    many_asked,
    mark_own_file,
    outside_figures,
    own_accounts,
    own_files_open,
    own_files_removable,
    own_mark_audiences,
    own_version,
    paper_of,
    papers_for,
    remove_own,
    shown_resources,
    tell_own_file,
    typed_own,
    waiting_elsewhere,
)
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.list_action import ActionNotFound, FieldErrors, RecordChanged
from dotmac_kernel.lists import (
    ActionRefused,
    ListContext,
    SearchedOptions,
    action_field_options,
)
from dotmac_kernel.middleware.security_headers import allow_own_location
from dotmac_kernel.needs import noting, save_notes
from dotmac_kernel.outside_switches import closed_rights
from dotmac_kernel.own_pages import OWN_PAGE_POINT, OwnPage
from dotmac_kernel.portal_web import account_path
from dotmac_kernel.record_actions import OutsidePage, ShownOnce, offers, taking
from dotmac_kernel.record_comments import record_comments_road
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_own_fields import own_fields, own_fields_road
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.suggestions import Suggested, SuggestedOptions
from dotmac_kernel.templating import render, titled
from dotmac_kernel.web_deps import require_web_party
from dotmac_kernel.web_surfaces import (
    CUSTOMER,
    STAFF,
    qualified_route_name,
    surface_path,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile
from starlette.routing import NoMatchFound

from dotmac_portal.replies import MAX_FILES, MAX_LENGTH, Reply, reply_of
from dotmac_portal.settings import OWN_SHOWN
from dotmac_portal.words import words_for

_PAGE = 25


@dataclass(frozen=True)
class _Asker:
    request: Request
    ctx: ListContext
    person: SignedInPerson
    audience: str
    #: Search words sent in a POST, where they may not stand in the address.
    posted: Mapping[str, str] | None = None

    @property
    def find(self) -> Mapping[str, str]:
        return self.request.query_params if self.posted is None else self.posted

    @property
    def viewer(self) -> Viewer:
        return Viewer(self.person.id, self.ctx.can, self.audience, db=self.ctx.db)

    @property
    def words(self) -> dict[str, str]:
        registry = getattr(self.request.app.state, "wording_registry", None)
        return words_for(registry, self.ctx.db, self.ctx.tenant_id)

    @property
    def scope(self) -> TenantScope:
        return TenantScope(self.ctx.tenant_id)

    def of_modules_on(self) -> list[Resource]:
        surface = getattr(self.request.state, "surface_context", None)
        enabled = getattr(surface, "enabled_modules", frozenset())
        return [
            item
            for item in shown_resources(self.audience)
            if item.code.split(".")[0] in enabled
        ]

    def kinds(self) -> list[Resource]:
        """What this person may see, of the modules that are on."""
        return [item for item in self.of_modules_on() if _may_read(item, self.viewer)]

    def kind(self, code: str) -> Resource:
        for item in self.kinds():
            if item.code == code:
                return item
        raise NotFoundError("There is no such page.")

    def url(self, name: str, **params: object) -> str:
        return surface_path(self.request, name, **params)


def _may_read(item: Resource, viewer: Viewer) -> bool:
    """A reader that can't say who may read it shows nothing."""
    reader = item.data.reader
    return isinstance(reader, GuardedReader) and reader.may_read(viewer)


def _said(item: Resource, audience: str) -> Any:
    return next(s for s in item.model.__kind__.shown if s.audience == audience)


def _own(item: Resource, audience: str) -> bool:
    """The account's own record: their details. A list given a name of its own
    is a list, also where it is matched by the account's id."""
    said = _said(item, audience)
    return said.account == "id" and not said.named


def _named(item: Resource, audience: str) -> str:
    return _said(item, audience).named or item.data.label


def _parent(item: Resource) -> tuple[str, str]:
    """The column of a child's record that names the record it belongs to, and
    that record's kind; empty for a kind that stands alone."""
    column = item.model.__kind__.parent
    said = field_of(item.model.__table__.c[column]) if column else None
    return (column, said.link) if said and said.link else ("", "")


def _top(asker: _Asker) -> list[Resource]:
    """What has pages of its own: a child is shown on its parent's."""
    kinds = asker.kinds()
    held = {item.model.__kind__.code for item in kinds}
    return [item for item in kinds if _parent(item)[1] not in held]


def _columns(asker: _Asker, item: Resource) -> list[Any]:
    """The fields given to the audience, in the order the definition names them."""
    declared = {c.name: c for c in item.data.columns}
    shown = _said(item, asker.audience).fields
    # an id whose record's name is shown beside it says nothing to a person
    named = {
        name
        for name, (_, kept) in optional_references(item.model.__table__).items()
        if kept in shown
    }
    return [
        declared[name]
        for name in _said(item, asker.audience).fields
        if name != "id"
        and name not in named
        and (
            declared[name].permission is None
            or asker.ctx.can(declared[name].permission)
        )
    ]


def _value(
    asker: _Asker, column: Any, value: object, item: Resource | None = None
) -> object:
    asked = None if item is None else item.own_asked.get(column.name)
    if value and asked and isinstance(asked[0].options, SearchedOptions):
        # a record they chose says its name, as they read it
        return dict(asked[0].options.named(asker.ctx, [str(value)])).get(str(value), "")
    chosen = {key: word.default for key, word in column.choices}
    if isinstance(value, bool):
        return asker.words["yes" if value else "no"]
    if value is None:
        return ""
    return chosen.get(str(value)) or said_value(value, _display(asker))


def _display(asker: _Asker) -> DisplaySettings:
    return load_display(asker.ctx.db, asker.ctx.tenant_id)


def _text(value: object) -> str:
    """A saved value as its input opens with it."""
    if value is None or value is False:
        return ""
    if value is True:
        return "1"
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _held(asker: _Asker, value: object) -> object:
    """A saved value as a person reads it."""
    if isinstance(value, date | Decimal):
        return said_value(value, _display(asker))
    return _text(value)


def _asked_of(step: Any) -> tuple[str, ...]:
    """What an action asks of another audience: its fields and its questions."""
    return (*step.own_sets, *(name for name, _ in step.ask))


def _opens(step: Any, shown: Sequence[str]) -> dict[str, str]:
    """What a question opens with for another audience: only a field of the
    record it is already shown, never a setting."""
    return {
        name: held
        for name, held in step.start
        if isinstance(held, str) and held in shown
    }


def _inputs(
    ctx: ListContext,
    item: Resource,
    names: Sequence[str],
    row: Any,
    opens: Mapping[str, str] | None = None,
    find: Mapping[str, str] | None = None,
    ticks: Mapping[str, Suggested] | None = None,
) -> list[dict[str, Any]]:
    out = []
    for name in names:
        if ticks and name in ticks and row is not None:
            asked = item.own_asked[name][0]
            out.append(
                {
                    "name": f"set_{name}",
                    "label": asked.label.default,
                    "help": asked.help.default if asked.help else "",
                    "kind": "ticks",
                    "required": False,
                    "options": [
                        (one.value, one.words) for one in ticks[name].of(ctx, row.id)
                    ],
                    "value": "",
                }
            )
            continue
        asked = item.own_asked[name][0]
        suggested = isinstance(asked.options, SuggestedOptions)
        if suggested and row is not None:
            asked = for_own_record(ctx, asked, row.id)
        options = (
            list(action_field_options(ctx, asked)) if asked.kind == "select" else []
        )
        value = (
            ""
            if row is None
            else _text(getattr(row, (opens or {}).get(name, name), None))
        )
        if suggested and options:  # it opens on the first suggested
            value = options[0][0]
        search: dict[str, str] = {}
        if isinstance(asked.options, SearchedOptions) and not suggested:
            # more than are offered at once: words find the others
            words = (find or {}).get(f"find_set_{name}", "")
            if words or asked.options.more(ctx):
                search = {"search": words}
                if getattr(asked.options, "by_post", False):
                    search["post"] = "1"
            if words:
                options = list(asked.options.find(ctx, words))
            if value and value not in {key for key, _ in options}:
                options += list(asked.options.named(ctx, [value]))
        if asked.kind == "select" and not asked.required and not options:
            if not search and not value:
                continue  # nothing to choose from
        out.append(
            {
                "name": f"set_{name}",
                "label": asked.label.default,
                "help": asked.help.default if asked.help else "",
                "kind": asked.kind,
                "required": asked.required,
                "max_length": asked.max_length,
                "options": options,
                "value": value,
                **search,
            }
        )
    return out


async def _form(request: Request) -> dict[str, str]:
    return {k: str(v) for k, v in (await request.form()).items()}


#: Read no more of one file than any use allows, and one byte to see it is over.
_MOST_BYTES = 20 * 1024 * 1024 + 1


async def _act_form(
    request: Request,
) -> tuple[dict[str, str], list[tuple[str, UploadFile]]]:
    """An action's answers: the typed ones, and the files, still unread."""
    text: dict[str, str] = {}
    files: list[tuple[str, UploadFile]] = []
    ticked: dict[str, list[str]] = {}
    for name, value in (await request.form()).multi_items():
        if isinstance(value, str) and name.startswith("tick_"):
            ticked.setdefault(name.removeprefix("tick_"), []).append(value)
        elif isinstance(value, str):
            text[name] = value
        elif value.filename:
            files.append((name.removeprefix("set_"), value))
    # ticked boxes arrive as the one value the question takes
    text.update({name: json.dumps(values) for name, values in ticked.items()})
    return text, files


async def _reply_form(request: Request) -> tuple[dict[str, str], list[UploadFile]]:
    """The files stay unread until it is known who asks, and on what."""
    text: dict[str, str] = {}
    files: list[UploadFile] = []
    for name, value in (await request.form()).multi_items():
        if isinstance(value, str):
            text[name] = value
        elif value.filename and len(files) < MAX_FILES:
            files.append(value)
    return text, files


def _read(files: Sequence[UploadFile]) -> list[bytes]:
    """Each read no further than any file use takes."""
    return [each.file.read(_MOST_BYTES) for each in files]


def _given(form: Mapping[str, str]) -> dict[str, str]:
    return {k.removeprefix("set_"): v for k, v in form.items() if k.startswith("set_")}


def _page_only(item: Resource, name: str) -> bool:
    column = item.model.__table__.c.get(name)
    if column is None:  # a figure its owner works out
        figure = next((c for c in item.data.columns if c.name == name), None)
        said_uses = None if figure is None else figure.uses
        return said_uses is not None and not said_uses & Use.LIST
    if type(column.type) is not sa.Text:
        return False
    said = field_of(column)
    return said is not None and said.uses is not None and not said.uses & Use.LIST


def _rows(
    asker: _Asker,
    item: Resource,
    *,
    after: str | None = None,
    record_id: UUID | None = None,
    under: UUID | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Their own records, with the given fields only."""
    columns = _columns(asker, item)
    parent = _parent(item)[0]
    query = DatasetQuery(
        asker.viewer,
        ("id", *(c.name for c in columns)),
        {},
        after,
        _PAGE if record_id is None else 1,
        ids=() if record_id is None else (str(record_id),),
        # the column that says which record isn't one they are given
        under="" if under is None else str(under),
    )
    try:
        page = item.data.reader.page(asker.ctx.db, asker.scope, query)
    except QueryRefused:
        raise NotFoundError("There is no such page.") from None
    title = _title(asker, item)
    found = [
        {
            "id": row["id"],
            "title": row.get(title) or "",
            "url": asker.url("record", code=item.code, record_id=row["id"]),
            "facts": [
                (c.label or c.name, _value(asker, c, row[c.name], item))
                for c in columns
                # nothing is said where there is nothing to say
                if row[c.name] != ""
                # a title of their own stands in place of the kind's
                and (
                    title == item.model.__kind__.title
                    or c.name != item.model.__kind__.title
                )
                and (under is None or c.name != parent)
                # a long text is read on the record's page, not down a list
                and (record_id is not None or not _page_only(item, c.name))
            ],
        }
        for row in page.rows
    ]
    return found, page.next


def _totals(asker: _Asker, item: Resource) -> list[tuple[str, list[str]]]:
    """The totals the list declares, over their own records only."""
    every = DatasetQuery(asker.viewer, ("id",), {}, None, 1)
    found: list[tuple[str, list[str]]] = []
    reader = item.data.reader
    if not isinstance(reader, FiguringReader):
        return found
    for card in item.kind.declared.spec.cards:
        if not card.total:
            continue
        sums = reader.figure(asker.ctx.db, asker.scope, every, card.filters, card.total)
        said = [f"{money} {total:,.2f}".strip() for money, total in sums]
        if said:
            found.append((card.label.default, said))
    return found


def _title(asker: _Asker, item: Resource) -> str:
    """The field that names a record for this person."""
    return _said(item, asker.audience).title or item.model.__kind__.title


def _label(asker: _Asker, item: Resource) -> str:
    if _own(item, asker.audience):
        return asker.words["my_details"]
    return _named(item, asker.audience)


def _area(asker: _Asker, area: str) -> str:
    return asker.words[f"area_{area or 'more'}"]


def _own_pages(asker: _Asker) -> list[OwnPage]:
    """The pages of one's own that the modules which are on give this portal."""
    try:
        entries = active_contributions(OWN_PAGE_POINT)
    except ContributionError:
        return []
    surface = getattr(asker.request.state, "surface_context", None)
    enabled = getattr(surface, "enabled_modules", frozenset())
    return [
        each
        for each in entries
        if isinstance(each, OwnPage)
        and asker.audience in each.audiences
        and each.code.split(".")[0] in enabled
    ]


def _own_page(asker: _Asker, code: str) -> OwnPage:
    for each in _own_pages(asker):
        if each.code == code:
            return each
    raise NotFoundError("There is no such page.")


def _theirs_to_change(asker: _Asker) -> None:
    """Somebody who only looks on changes nothing of the person's own."""
    if asker.person.read_only or asker.person.on_behalf_of is not None:
        raise ForbiddenError("This can be read here, not changed.")


def _own_view(
    asker: _Asker, each: OwnPage, *, page: int = 1, saved: bool = False
) -> HTMLResponse:
    context: dict[str, Any] = {
        **titled(asker.request, each.label.default),
        "heading": each.label.default,
        "saved": saved,
        "lines": None,
        "ticks": None,
    }
    if each.lines is not None:
        page = max(page, 1)
        lines, more = each.lines(asker.ctx, page)
        here = asker.url("own", code=each.code)
        context["lines"] = [
            (line, said_value(line.at, _display(asker))) for line in lines
        ]
        context["read_url"] = (
            asker.url("own_read", code=each.code)
            if each.mark_read is not None and any(line.new for line in lines)
            else ""
        )
        context["newer_url"] = f"{here}?page={page - 1}" if page > 1 else ""
        context["older_url"] = f"{here}?page={page + 1}" if more else ""
    elif each.ticks is not None:
        ticks = list(each.ticks(asker.ctx))
        context["save_url"] = asker.url("own_save", code=each.code)
        context["ticks"] = (
            [
                {
                    "name": "chosen",
                    "label": "",
                    "help": "",
                    "kind": "ticks",
                    "options": [(tick.value, tick.label) for tick in ticks],
                    "ticked": [tick.value for tick in ticks if tick.on],
                }
            ]
            if ticks
            else []
        )
    return _render(asker, "own.html", context)


async def _ticked(request: Request) -> frozenset[str]:
    form = await request.form()
    return frozenset(str(value) for value in form.getlist("tick_chosen"))


def _menu(
    asker: _Asker, account: str | None
) -> list[tuple[str, list[tuple[str, str]]]]:
    """The menu in the groups the definitions name; a portal whose definitions
    name none keeps one plain list."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for item in _top(asker):
        link = (_label(asker, item), asker.url("records", code=item.code))
        groups.setdefault(_said(item, asker.audience).area, []).append(link)
    plain = not any(groups.keys() - {""})
    for each in _own_pages(asker):
        link = (each.label.default, asker.url("own", code=each.code))
        groups.setdefault("" if plain else each.area, []).append(link)
    if account:
        groups.setdefault("" if plain else "me", []).append(
            (asker.words["sign_in"], account)
        )
    return [
        ("" if plain else _area(asker, area), groups[area])
        for area in (*AREAS, "")
        if area in groups
    ]


def _may_ask(asker: _Asker, item: Resource) -> bool:
    """They can start one of these themselves."""
    said = _said(item, asker.audience)
    kind = item.model.__kind__
    return bool(
        said.creates
        and asker.ctx.can(kind.audience_right(asker.audience, "create"))
        and (item.sends_when is None or item.sends_when(asker.ctx))
    )


def _says_waiting(value: object, values: Sequence[str]) -> bool:
    """A field's value says the record waits for them: one of the named values,
    or, with none named, an amount above nought."""
    if values:
        return str(getattr(value, "value", value)) in values
    try:
        return Decimal(str(value).replace(",", "")) > 0
    except InvalidOperation:
        return False


def _waiting_of(
    asker: _Asker, item: Resource, owing: dict[str, list[Decimal]]
) -> list[tuple[str, str]]:
    """``(words, address)`` of their records of one kind that wait for them.
    Amounts still to pay are added into ``owing``, by currency."""
    said = _said(item, asker.audience)
    if not (said.waits or said.waits_for or said.waits_until):
        return []
    title = _title(asker, item)
    wanted = ["id", *(name for name, _ in said.waits)]
    wanted += [said.waits_until] if said.waits_until else []
    wanted += [c.name for c in _columns(asker, item) if c.name in (title, "currency")]
    found: list[tuple[str, str]] = []
    after, seen = None, 0
    while True:
        query = DatasetQuery(
            asker.viewer, tuple(dict.fromkeys(wanted)), {}, after, _PAGE
        )
        page = item.data.reader.page(asker.ctx.db, asker.scope, query)
        for row in page.rows:
            held = [
                (values, row[name])
                for name, values in said.waits
                if _says_waiting(row[name], values)
            ]
            offered = said.waits_for and any(
                offer.why_not is None and offer.code in said.waits_for
                for offer in offers(asker.ctx, item.model, UUID(str(row["id"])))
            )
            until = row.get(said.waits_until) if said.waits_until else None
            if not (held or offered or until):
                continue
            words = f"{_label(asker, item)}: {row.get(title) or asker.words['open']}"
            for values, value in held[:1]:
                if values:
                    continue
                code = str(row.get("currency") or "")  # an amount still to pay
                words += f", {said_value(value, _display(asker))} {code}".rstrip()
                owing.setdefault(code, []).append(Decimal(str(value).replace(",", "")))
            if until:
                day = said_value(until, _display(asker))
                words += f", {asker.words['by_day'].format(day=day)}"
            found.append(
                (words, asker.url("record", code=item.code, record_id=row["id"]))
            )
        after, seen = page.next, seen + len(page.rows)
        if not after or seen >= _MOST_LINES:
            return found


def _start(asker: _Asker) -> dict[str, Any]:
    """What waits for them, then what they have running, then the rest."""
    waiting: list[tuple[str, str]] = []
    leading: list[dict[str, Any]] = []
    rest: dict[str, list[tuple[str, int, str]]] = {}
    asks: list[tuple[str, str]] = []
    owing: dict[str, list[Decimal]] = {}
    for item in _top(asker):
        said = _said(item, asker.audience)
        url = asker.url("records", code=item.code)
        may_ask = _may_ask(asker, item)
        if may_ask:
            asks.append((_label(asker, item), url))
        waiting += _waiting_of(asker, item, owing)
        if said.on_start:
            rows, _ = _rows(asker, item)
            leading.append({"label": _label(asker, item), "url": url, "rows": rows})
            continue
        if _own(item, asker.audience):
            continue
        query = DatasetQuery(asker.viewer, ("id",), {}, None, 1)
        count = item.data.reader.count(asker.ctx.db, asker.scope, query)
        if count or may_ask:  # an empty list they can't add to says nothing
            rest.setdefault(said.area, []).append((_label(asker, item), count, url))
    for words, route, asked in waiting_elsewhere(
        asker.ctx.db, asker.ctx.tenant_id, asker.person.id
    ):
        try:
            path = surface_path(asker.request, route)
        except NoMatchFound:
            continue
        waiting.append((words, f"{path}?{asked}"))
    nothing = bool(leading) and not any(each["rows"] for each in leading)
    reach = ""
    if nothing:
        brand = load_branding(asker.ctx.db, asker.ctx.tenant_id)
        reach = str(brand.get("support_email") or "")
        reach = "" if reach == "support@example.com" else reach
    return {
        # one debt appears once: the invoices, and under them what they come to
        "totals": [
            f"{said_value(sum(each), _display(asker))} {code}".rstrip()
            for code, each in sorted(owing.items())
            if len(each) > 1
        ],
        "waiting": waiting,
        "leading": [each for each in leading if each["rows"]],
        "nothing": nothing,
        "asks": asks if nothing else [],
        "reach": reach,
        "groups": [
            (_area(asker, area) if area or len(rest) > 1 else "", rest[area])
            for area in (*AREAS, "")
            if area in rest
        ],
    }


def _render(
    asker: _Asker, name: str, context: Mapping[str, Any], status: int = 200
) -> HTMLResponse:
    words = asker.words
    account = account_path(asker.request, asker.audience)
    response = render(
        asker.request,
        f"portal/{name}",
        {
            "words": words,
            "menu": _menu(asker, account),
            "home_url": asker.url("home"),
            "person": asker.person.display_name,
            **context,
        },
        status_code=status,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


#: The most lines of one kind a sealed action is offered over. A longer record
#: can't be shown whole, so it is not acted on here.
_MOST_LINES = 500


def _all_under(
    asker: _Asker, child: Resource, record_id: UUID
) -> tuple[list[dict[str, Any]], bool]:
    """Every line under the record, page after page, and whether that is all."""
    rows, after = _rows(asker, child, under=record_id)
    while after and len(rows) < _MOST_LINES:
        more, after = _rows(asker, child, under=record_id, after=after)
        rows += more
    return rows, not after


def _further(asker: _Asker, item: Resource, record_id: UUID) -> list[tuple[str, str]]:
    """The organisation's own fields marked for this audience, and no others;
    the record was found among their own."""
    mine = [f for f in own_fields(asker.ctx, item) if asker.audience in f.audiences]
    road = own_fields_road()
    if road is None or not mine or asker.audience not in OTHERS:
        return []
    values = road.read(asker.ctx, item.code, record_id)
    out = []
    for own in mine:
        held = values.get(own.name, "")
        if held:
            out.extend(pair for pair in own.shown(held) if pair[1])
    return out


def _whole(
    asker: _Asker, item: Resource, record_id: UUID
) -> list[tuple[Resource, list[dict[str, Any]]]] | None:
    """The record's lines, all of them; None when some can't be shown to this
    person: too many, or a kind of line they may not read."""
    kind = item.model.__kind__.code
    children = [c for c in asker.kinds() if _parent(c)[1] == kind]
    declared = [c for c in asker.of_modules_on() if _parent(c)[1] == kind]
    if len(children) != len(declared):
        return None
    out = []
    for child in children:
        rows, complete = _all_under(asker, child, record_id)
        if not complete:
            return None
        out.append((child, rows))
    return out


def _seal(asker: _Asker, item: Resource, record_id: UUID) -> str:
    """One fingerprint of what the record's page says of it and all its lines;
    empty when it can't say all of them."""
    lines = _whole(asker, item, record_id)
    if lines is None:
        return ""
    shown = [_rows(asker, item, record_id=record_id)[0]]
    shown += [rows for _, rows in lines]
    said = [
        [[str(value) for _, value in row["facts"]] for row in rows] for rows in shown
    ]
    return sha256(json.dumps(said).encode()).hexdigest()


def _first_seen(asker: _Asker, said: Any, row: Any) -> None:
    """When this audience first opened the record; kept once."""
    if not said.seen or getattr(row, said.seen) is not None:
        return
    kind = row.__kind__
    if said.seen_in:
        status = getattr(row, kind.lifecycle.column)
        if str(getattr(status, "value", status)) not in said.seen_in:
            return
    setattr(row, said.seen, asker.ctx.now)
    asker.ctx.db.flush()


def _status(item: Resource, row: Any) -> str:
    """The record's status; empty for a kind without steps."""
    life = item.model.__kind__.lifecycle
    held = getattr(row, life.column) if life.actions else ""
    return str(getattr(held, "value", held))


def _files_asked(step: Any) -> tuple[str, ...]:
    return tuple(name for name, asked in step.ask if isinstance(asked, FileAnswer))


def _buttons(
    asker: _Asker,
    item: Resource,
    record_id: UUID,
    row: Any,
    named: Sequence[str],
    seal: str,
) -> list[dict[str, Any]]:
    """The record's own actions among ``named`` that this person can press."""
    if not named:
        return []
    said = _said(item, asker.audience)
    steps = {s.code: s for s in item.model.__kind__.record_actions}
    road = record_files_road()
    takes_files = road is not None and road.add is not None and _files_on(asker)
    return [
        {
            "label": offer.label,
            "needs_reason": offer.needs_reason,
            "seal": seal if offer.code in said.sealed else "",
            "url": asker.url(
                "act", code=item.code, record_id=record_id, action=offer.code
            ),
            "token": uuid4().hex,
            "inputs": _inputs(
                asker.ctx,
                item,
                _asked_of(steps[offer.code]),
                row,
                _opens(steps[offer.code], said.fields),
                find=asker.find,
                ticks=many_asked(item, offer.code),
            ),
        }
        for offer in offers(asker.ctx, item.model, record_id)
        if offer.why_not is None
        and offer.code in named
        and (takes_files or not _files_asked(steps[offer.code]))
        # nobody acts here on what they were not shown whole
        and (seal or offer.code not in said.sealed)
    ]


def _record_page(
    asker: _Asker,
    item: Resource,
    record_id: UUID,
    error: str = "",
    pressed: Mapping[str, Any] | None = None,
) -> HTMLResponse:
    rows, _ = _rows(asker, item, record_id=record_id)
    if not rows:
        raise NotFoundError("The record is not there.")
    said = _said(item, asker.audience)
    row: Any = asker.ctx.db.get(item.model, record_id)
    _first_seen(asker, said, row)
    edit = None
    if said.changes and asker.ctx.can(
        item.model.__kind__.audience_right(asker.audience, "change")
    ):
        edit = {
            "url": asker.url("change", code=item.code, record_id=record_id),
            "version": own_version(row),
            "inputs": _inputs(
                asker.ctx,
                item,
                said.changes,
                row,
                find=asker.find,
            ),
        }
    seal = _seal(asker, item, record_id) if said.sealed else ""
    if said.sealed and not seal and not error:
        error = asker.words["too_long"]
    actions = _buttons(asker, item, record_id, row, said.actions, seal)
    # what is drawn here from a record this one links: that record's own press
    for code, linked_id, named in linked_actions(asker.ctx, item, row):
        other = next((k for k in asker.kinds() if k.model.__kind__.code == code), None)
        if other is None or not _rows(asker, other, record_id=linked_id)[0]:
            continue
        theirs = _said(other, asker.audience)
        # nothing sealed: what it agrees to isn't shown on this page
        offered = tuple(
            c for c in named if c in theirs.actions and c not in theirs.sealed
        )
        actions += _buttons(
            asker,
            other,
            linked_id,
            asker.ctx.db.get(other.model, linked_id),
            offered,
            "",
        )
    files, attach = _files(asker, item, record_id)
    papers = [
        {
            "label": paper.label.default,
            "url": asker.url(
                "paper", code=item.code, record_id=record_id, paper=paper.code
            ),
            "questions": [
                {
                    "name": asked.name,
                    "label": asked.label.default,
                    "kind": asked.kind,
                    "required": asked.required,
                    "value": "",
                }
                for asked in paper.ask
            ],
        }
        for paper in papers_for(asker.ctx, item, record_id)
    ]
    asked = asked_form(asker.ctx, item, record_id) if _forms_on(asker) else None
    answering = asked and {
        "name": asked.name,
        "questions": asked.questions,
        "url": asker.url("answer", code=item.code, record_id=record_id),
        "token": uuid4().hex,
    }
    road = record_comments_road()
    # only those marked for this audience; the record was found among their own
    notes = (
        road.listed(asker.ctx, item.code, record_id, asker.audience)
        if road is not None and asker.audience in OTHERS
        else ()
    )
    comments = [
        (
            said_value(
                company_day(asker.ctx.db, asker.ctx.tenant_id, note.written_at),
                _display(asker),
            ),
            note.body,
        )
        for note in notes
    ]
    further = _further(asker, item, record_id)
    secrets = []
    if said.secrets and asker.ctx.can(
        item.model.__kind__.audience_right(asker.audience, "change")
    ):
        for name in said.secrets:
            taken = item.own_secrets[name]
            if taken.offered is not None and not taken.offered(asker.ctx, record_id):
                continue
            why = None if taken.closed is None else taken.closed(asker.ctx, record_id)
            secrets.append(
                {
                    "label": taken.label,
                    "is_set": taken.is_set(asker.ctx, record_id),
                    "said": ()
                    if taken.said is None
                    else taken.said(asker.ctx, record_id),
                    "closed": why,
                    "confirm": taken.confirm,
                    "twice": taken.twice,
                    "plain": taken.plain,
                    "url": asker.url(
                        "secret", code=item.code, record_id=record_id, field=name
                    ),
                }
            )
    reply = reply_of(item.model.__kind__.code)
    # The records under this one that they may see, the first page of each.
    # where an action is sealed to the page, every line is on it
    under = [
        {
            "heading": child.data.label,
            "rows": _all_under(asker, child, record_id)[0]
            if said.sealed
            else _rows(asker, child, under=record_id)[0],
        }
        for child in asker.kinds()
        if _parent(child)[1] == item.model.__kind__.code
    ]
    if reply is not None and reply.sent is not None:
        files += [
            (
                name,
                asker.url(
                    "sent_file",
                    code=item.code,
                    record_id=record_id,
                    file_id=file_id,
                ),
            )
            for file_id, name in reply.sent(asker.ctx, record_id)
        ]
    adds = []
    for line in item.lines:
        given = next(
            (s for s in line.model.__kind__.shown if s.audience == asker.audience), None
        )
        kind = line.model.__kind__
        if (
            given is None
            or not given.creates
            or not item.model.__kind__.lifecycle.lines_open(
                kind.code, _status(item, row)
            )
            or not asker.ctx.can(kind.audience_right(asker.audience, "create"))
        ):
            continue
        adds.append(
            {
                "title": kind.name,
                "url": asker.url("send", code=line.code) + f"?parent={record_id}",
                "token": uuid4().hex,
                "inputs": _inputs(
                    asker.ctx,
                    line,
                    given.creates,
                    None,
                    find=asker.find,
                ),
            }
        )
    private = [
        (
            field_of(item.model.__table__.c[name]).label,
            _held(asker, getattr(row, name, None)),
        )
        for name in said.private
    ]
    drawn = (
        item.own_record
        if asker.audience == OWN
        else (item.outside_record or {}).get(asker.audience)
    )
    # the row above was found, so the record is this person's
    detail = None if drawn is None else drawn(asker.ctx, record_id)
    links = []
    for link in detail.links if detail is not None else ():
        try:
            name = qualified_route_name(
                asker.request.state.surface_context.facet,
                link.to.module,
                link.to.surface,
                link.to.route_name,
            )
            links.append((link.label, str(asker.request.url_for(name).path)))
        except NoMatchFound:
            continue
    return _render(
        asker,
        "record.html",
        {
            # buttons that agree to what this page shows
            "does": [
                {
                    "label": each.label,
                    "url": asker.url("do", code=item.code, word=each.code),
                    "shown": each.shows(asker.ctx),
                }
                for each in item.own_do
                if each.shows is not None
                and asker.audience == OWN
                and asker.ctx.can(
                    item.model.__kind__.audience_right(asker.audience, each.code)
                )
                and each.offered(asker.ctx)
            ],
            "record": rows[0],
            "here": asker.url("record", code=item.code, record_id=record_id),
            "find_url": asker.url("find", code=item.code, record_id=record_id),
            "detail": detail,
            "links": links,
            "private": private,
            "edit": edit,
            "secrets": secrets,
            "actions": actions,
            "files": files,
            "papers": papers,
            "comments": comments,
            "further": further,
            "answering": answering,
            "attach": attach,
            "adds": adds,
            "lines": _lines(asker, item, record_id, row),
            "error": error,
            "pressed": pressed,
            "under": under,
            "reply": reply
            and {
                "label": reply.label.default,
                "url": asker.url("reply", code=item.code, record_id=record_id),
                "token": uuid4().hex,
                "max_length": MAX_LENGTH,
                "accept": reply.accept,
            },
        },
        409 if error else 200,
    )


def _lines(
    asker: _Asker, item: Resource, record_id: UUID, row: Any
) -> list[dict[str, Any]]:
    """The lines of one's own record, and while it takes lines, the form that
    changes each and the button that removes it."""
    out = []
    for line in item.lines:
        kind = line.model.__kind__
        said = next((s for s in kind.shown if s.audience == asker.audience), None)
        if said is None or not _may_read(line, asker.viewer):
            continue
        columns = _columns(asker, line)
        query = DatasetQuery(
            asker.viewer,
            ("id", *(c.name for c in columns)),
            {},
            None,
            _PAGE,
            owners=(str(record_id),),
        )
        found = line.data.reader.page(asker.ctx.db, asker.scope, query).rows
        draft = item.model.__kind__.lifecycle.lines_open(kind.code, _status(item, row))
        held = {
            word: draft and asker.ctx.can(kind.audience_right(asker.audience, word))
            for word in ("change", "create")
        }
        rows = []
        for each in found:
            stored: Any = asker.ctx.db.get(line.model, UUID(str(each["id"])))
            rows.append(
                {
                    "facts": [
                        (c.label or c.name, _value(asker, c, each[c.name], line))
                        for c in columns
                    ],
                    "url": asker.url(
                        "line",
                        code=item.code,
                        record_id=record_id,
                        line_code=line.code,
                        line_id=each["id"],
                    ),
                    "version": own_version(stored),
                    "inputs": _inputs(asker.ctx, line, said.changes, stored)
                    if said.changes and held["change"]
                    else [],
                    "remove": bool(said.creates) and held["create"],
                    **_line_files(asker, item, record_id, line, UUID(str(each["id"]))),
                }
            )
        if rows:
            out.append({"title": kind.name, "rows": rows})
    return out


def _line_files(
    asker: _Asker, item: Resource, record_id: UUID, line: Resource, line_id: UUID
) -> dict[str, Any]:
    """One line's files; adding or taking one comes back to the record's page."""
    files, attach = _files(asker, line, line_id)
    back = f"?on={item.code}&rec={record_id}"
    for each in files:
        each["remove"] = each["remove"] and each["remove"] + back
    return {"files": files, "attach": attach and attach + back}


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:  # no account of theirs
        raise ActionNotFound("create") from None


def _account_box(asker: _Asker, item: Resource) -> list[dict[str, Any]]:
    """Which account a new record is for, where the person has several."""
    accounts = own_accounts(asker.ctx, item)
    if not accounts:
        return []
    return [
        {
            "name": "for_account",
            "label": asker.words["account"],
            "kind": "select",
            "required": True,
            "options": list(accounts),
            "value": "",
        }
    ]


def _still_theirs(asker: _Asker, item: Resource, record_id: UUID, lock: bool) -> None:
    """Raises unless the record is still shown to them; with ``lock`` it is held."""
    if not _rows(asker, item, record_id=record_id)[0]:
        raise NotFoundError("There is no such page.")
    if lock:
        asker.ctx.db.execute(
            select(item.model.id).where(item.model.id == record_id).with_for_update()
        )


def _opening(item: Resource) -> Reply | None:
    """The answer a new record's files go by, where the module takes them."""
    reply = reply_of(item.model.__kind__.code)
    if reply is None or not reply.accept or reply.opening is None:
        return None
    return reply


def _theirs(asker: _Asker, item: Resource, record_id: UUID, lock: bool) -> None:
    own_files_open(asker.ctx, item, record_id, lock=lock)


def _files_on(asker: _Asker) -> bool:
    surface = getattr(asker.request.state, "surface_context", None)
    return "files" in getattr(surface, "enabled_modules", frozenset())


def _files(
    asker: _Asker, item: Resource, record_id: UUID
) -> tuple[list[dict[str, str]], str]:
    """The record's files this person may take, each with the address that
    takes it away where they may, and the address a new one goes to."""
    road = record_files_road()
    if road is None or not _files_on(asker):
        return [], ""
    kind = item.code
    where = {"code": item.code, "record_id": record_id}
    open_, mine, removes = False, frozenset[UUID](), frozenset[UUID]()
    marks: Mapping[UUID, frozenset[str]] = {}
    audiences: tuple[str, ...] = ()
    if road.removable is not None and _said(item, asker.audience).attaches:
        try:
            own_files_open(asker.ctx, item, record_id, lock=False)
        except (ActionNotFound, ActionRefused):
            pass
        else:
            open_ = True
            # theirs: shown to others while the record takes files; taken
            # away only while it is at its start
            mine = road.removable(asker.ctx, kind, record_id)
            if own_files_removable(asker.ctx, item, record_id):
                removes = mine
            audiences = own_mark_audiences(asker.ctx, item)
            if audiences and road.marks is not None:
                marks = road.marks(asker.ctx, kind, record_id)
    found = [
        {
            "name": name,
            "url": asker.url("record_file", file_id=file_id, **where),
            "remove": asker.url("detach", file_id=file_id, **where)
            if file_id in removes
            else "",
            # who else may be shown this file of theirs
            "marks": [
                {
                    "label": asker.words[
                        ("hide_from_" if a in marks[file_id] else "show_to_") + a
                    ],
                    "url": asker.url("mark", file_id=file_id, **where)
                    + f"?audience={a}&shown={0 if a in marks[file_id] else 1}",
                }
                for a in audiences
                if file_id in mine and file_id in marks
            ],
        }
        for file_id, name in road.named(asker.ctx, kind, record_id)
    ]
    return found, asker.url("attach", **where) if open_ else ""


def _given_file(given: Any) -> Response:
    """Kept nowhere: the file is the answer to this post."""
    return Response(
        given.body,
        media_type=given.content_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(given.name),
        },
    )


async def _answers(request: Request) -> dict[str, list[str]]:
    held = await request.form()
    return {
        name: [str(v) for v in held.getlist(name)]
        for name in held
        if name != "csrf_token"
    }


def _forms_on(asker: _Asker) -> bool:
    surface = getattr(asker.request.state, "surface_context", None)
    return "forms" in getattr(surface, "enabled_modules", frozenset())


async def _upload(request: Request) -> bytes:
    """One file, read no further than any file use takes."""
    held = (await request.form()).get("file")
    if not isinstance(held, UploadFile):
        return b""
    return await held.read(_MOST_BYTES + 1)


def _refused(refusal: Exception) -> str:
    if isinstance(refusal, FieldErrors):
        return "; ".join(
            f"{name}: {e.word.default.format(**e.params)}"
            for name, e in refusal.errors.items()
        )
    if isinstance(refusal, ActionRefused):
        return refusal.word.default if refusal.word else refusal.reason
    return str(refusal)


def _records_page(
    asker: _Asker, item: Resource, after: str | None = None, error: str = ""
) -> Response:
    audience = asker.audience
    said = _said(item, audience)
    rows, following = _rows(asker, item, after=after)
    send = None
    if (
        said.creates
        and asker.ctx.can(item.model.__kind__.audience_right(audience, "create"))
        and (item.sends_when is None or item.sends_when(asker.ctx))
    ):
        send = {
            "accept": getattr(_opening(item), "accept", ""),
            "url": asker.url("send", code=item.code),
            "token": uuid4().hex,
            "inputs": [
                *_account_box(asker, item),
                *_inputs(
                    asker.ctx,
                    item,
                    said.creates,
                    None,
                    find=asker.find,
                ),
            ],
        }
    elif (
        _own(item, audience)
        and not (item.own_do or item.own_figures or item.outside_figures)
        and not after
        and len(rows) == 1
        and not following
    ):
        return RedirectResponse(rows[0]["url"], status_code=303)
    here = asker.url("records", code=item.code)
    kind = item.model.__kind__
    does = [
        {
            "label": each.label,
            "url": asker.url("do", code=item.code, word=each.code),
            "place": each.place is not None and each.place(asker.ctx),
        }
        for each in item.own_do
        if each.shows is None
        and asker.ctx.can(kind.audience_right(audience, each.code))
        and each.offered(asker.ctx)
    ]
    theirs = outside_figures(asker.ctx, item)
    figures = (
        list(item.own_figures(asker.ctx))
        if item.own_figures is not None and audience == OWN
        else list(theirs.figures)
    )
    if any(each["place"] for each in does):
        allow_own_location(asker.request)
    return _render(
        asker,
        "records.html",
        {
            "heading": _named(item, audience),
            "rows": rows,
            "totals": _totals(asker, item),
            "next_url": f"{here}?after={following}" if following else "",
            "file_url": asker.url("file", code=item.code) if said.files else "",
            "send": send,
            "here": here,
            "does": does,
            "figures": figures,
            "tables": theirs.tables,
            "error": error,
        },
        409 if error else 200,
    )


def _own_asker(request: Request, person: Any, db: Session, tenant: Any) -> _Asker:
    """A staff member for their own records: no role is asked and none of their
    staff rights go with them."""
    signed = isinstance(person, SignedInPerson)
    if signed and person.audience not in (None, STAFF):
        raise ForbiddenError("This is for staff.")
    if signed and person.on_behalf_of is not None:
        # seen as a colleague: these would be the colleague's own pay and claims
        raise ForbiddenError("Own records are not shown while viewing as another.")
    if resolve(db, OWN_SHOWN, tenant_id=tenant.id) is not True:
        raise NotFoundError("Not Found")
    mine = SignedInPerson(
        id=person.id,
        tenant_id=tenant.id,
        display_name=person.display_name,
        email=person.email,
        audience=OWN,
        permissions=audience_rights(OWN),
        read_only=person.read_only if signed else False,
        session_ref=(person.session_ref or "") if signed else "",
    )
    as_signed_in(db, mine)
    ctx = ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=mine,
        actor_id=str(mine.id),
        now=datetime.now(UTC),
        permissions=mine.permissions,
        audience=OWN,
    )
    return _Asker(request, ctx, mine, OWN)


def _own_way_in(path: Mapping[str, str]) -> bool:
    return any(
        item.code == path.get("code") and path.get("action") in _said(item, OWN).way_in
        for item in shown_resources(OWN)
    )


def router_for(audience: str) -> APIRouter:
    """The pages of one audience."""
    # staff's own share the staff pages' address, so they sit under their own
    router = APIRouter(prefix="/my" if audience == OWN else "")

    def asker(
        request: Request,
        person: Any = Depends(require_web_party),
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
    ) -> _Asker:
        if audience == OWN:
            return _own_asker(request, person, db, tenant)
        if not isinstance(person, SignedInPerson) or person.audience != audience:
            raise ForbiddenError("This portal is not for you.")
        held = frozenset(
            code
            for code in audience_rights(audience)
            | {
                c.permission
                for item in shown_resources(audience)
                for c in item.data.columns
                if c.permission
            }
            if authorize_party(db, tenant=tenant, party=person, code=code)
        )
        if audience == CUSTOMER:  # whatever the sign-in gave, a switch off holds
            held -= closed_rights(db, tenant.id)
        ctx = ListContext(
            db=db,
            tenant_id=tenant.id,
            actor=person,
            actor_id=str(person.id),
            now=datetime.now(UTC),
            permissions=held,
            audience=audience,
        )
        return _Asker(request, ctx, person, audience)

    @router.get("/", name="home", response_model=None)
    def home(who: _Asker = Depends(asker)) -> HTMLResponse:
        return _render(who, "home.html", _start(who))

    if audience != OWN:  # staff's own pages are the staff pages'

        @router.get("/own/{code}", name="own", response_model=None)
        def own(code: str, page: int = 1, who: _Asker = Depends(asker)) -> HTMLResponse:
            return _own_view(who, _own_page(who, code), page=page)

        @router.post("/own/{code}/read", name="own_read", response_model=None)
        def own_read(code: str, who: _Asker = Depends(asker)) -> RedirectResponse:
            each = _own_page(who, code)
            _theirs_to_change(who)
            if each.mark_read is None:
                raise NotFoundError("There is no such page.")
            each.mark_read(who.ctx)
            return RedirectResponse(who.url("own", code=code), status_code=303)

        @router.post("/own/{code}", name="own_save", response_model=None)
        def own_save(
            code: str,
            ticked: frozenset[str] = Depends(_ticked),
            who: _Asker = Depends(asker),
        ) -> HTMLResponse:
            each = _own_page(who, code)
            _theirs_to_change(who)
            if each.save is None:
                raise NotFoundError("There is no such page.")
            each.save(who.ctx, ticked)
            return _own_view(who, each, saved=True)

    @router.get("/records/{code}", name="records", response_model=None)
    def records(
        code: str, after: str | None = None, who: _Asker = Depends(asker)
    ) -> Response:
        return _records_page(who, who.kind(code), after)

    @router.post("/new/{code}", name="send", response_model=None)
    def send(
        code: str,
        parent: UUID | None = None,
        sent: tuple[dict[str, str], list[UploadFile]] = Depends(_reply_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        form, files = sent
        item = who.kind(code)
        attempt = who.ctx.db.begin_nested()  # the record and its files, or neither
        try:
            account = form.get("for_account", "")
            made = create_own(
                who.ctx,
                item,
                _given(form),
                form.get("token", ""),
                parent,
                _uuid(account) if account else None,
            )
            if files and (reply := _opening(item)) is not None:
                reply.save(
                    who.ctx,
                    made,
                    reply.opening.default,  # type: ignore[union-attr]
                    form.get("token", ""),
                    _read(files),
                    partial(_still_theirs, who, item, made),
                )
        except (ActionRefused, ConflictError, FieldErrors) as refusal:
            attempt.rollback()
            return _records_page(who, item, error=_refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        attempt.commit()
        return RedirectResponse(
            who.url("record", code=code, record_id=made), status_code=303
        )

    @router.post("/find/{code}/{record_id}", name="find", response_model=None)
    def find(
        code: str,
        record_id: UUID,
        form: dict[str, str] = Depends(_form),
        who: _Asker = Depends(asker),
    ) -> HTMLResponse:
        """The record's page again, with what the posted words found."""
        asked = replace(who, posted=form)
        return _record_page(asked, asked.kind(code), record_id)

    @router.get("/records/{code}/{record_id}", name="record", response_model=None)
    def record(
        code: str, record_id: UUID, who: _Asker = Depends(asker)
    ) -> HTMLResponse:
        return _record_page(who, who.kind(code), record_id)

    @router.get(
        "/records/{code}/{record_id}/files/{file_id}",
        name="record_file",
        response_model=None,
    )
    def record_file(
        code: str, record_id: UUID, file_id: UUID, who: _Asker = Depends(asker)
    ) -> Response:
        item = who.kind(code)
        road = record_files_road()
        if road is None or not _files_on(who):
            raise NotFoundError("There is no such file.")
        return road.hand_over(who.ctx, item.code, record_id, file_id)

    @router.get(
        "/records/{code}/{record_id}/sent/{file_id}",
        name="sent_file",
        response_model=None,
    )
    def sent_file(
        code: str, record_id: UUID, file_id: UUID, who: _Asker = Depends(asker)
    ) -> Response:
        item = who.kind(code)
        reply = reply_of(item.model.__kind__.code)

        def theirs(lock: bool) -> None:
            if not _rows(who, item, record_id=record_id)[0]:
                raise NotFoundError("There is no such file.")

        theirs(False)
        if reply is None or reply.fetch is None:
            raise NotFoundError("There is no such file.")
        return reply.fetch(who.ctx, record_id, file_id, theirs)

    # before "act", whose last part would take "reply" for an action
    @router.post("/records/{code}/{record_id}/reply", name="reply", response_model=None)
    def send_reply(
        code: str,
        record_id: UUID,
        sent: tuple[dict[str, str], list[UploadFile]] = Depends(_reply_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        form, files = sent
        item = who.kind(code)
        reply = reply_of(item.model.__kind__.code)
        token, text = form.get("token", ""), form.get("text", "").strip()
        # their own record, by the same query that shows it
        if reply is None or not token or not _rows(who, item, record_id=record_id)[0]:
            raise NotFoundError("There is no such page.")

        theirs = partial(_still_theirs, who, item, record_id)
        if text:
            try:
                reply.save(
                    who.ctx,
                    record_id,
                    text[:MAX_LENGTH],
                    token,
                    _read(files) if reply.accept else [],
                    theirs,
                )
            except ActionRefused as refusal:
                return _record_page(who, item, record_id, _refused(refusal))
            who.ctx.db.commit()
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    @router.post(
        "/records/{code}/{record_id}/{action}", name="act", response_model=None
    )
    def act(
        code: str,
        record_id: UUID,
        action: str,
        sent: tuple[dict[str, str], list[tuple[str, UploadFile]]] = Depends(_act_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        form, uploads = sent
        item = who.kind(code)
        step = next(
            (s for s in item.model.__kind__.record_actions if s.code == action),
            None,
        )
        token = form.get("token", "")
        if step is None or action not in _said(item, audience).actions or not token:
            raise NotFoundError("There is no such action.")
        if action in _said(item, audience).sealed:
            model: Any = item.model
            # locked first, so that nothing changes between comparing and doing
            who.ctx.db.execute(
                select(model.id).where(model.id == record_id).with_for_update()
            )
            if not _rows(who, item, record_id=record_id)[0]:
                raise NotFoundError("The record is not there.")
            now_shown = _seal(who, item, record_id)
            if not now_shown or form.get("shown", "") != now_shown:
                return _record_page(who, item, record_id, who.words["changed"])
        # the right and whose record it is come before anything is read or
        # worked out for it
        if (step.works_out is not None or step.ask) and not (
            who.ctx.can(item.model.__kind__.audience_right(audience, action))
            and _rows(who, item, record_id=record_id)[0]
        ):
            raise NotFoundError("There is no such action.")
        # "": show what it would do; the seal that answers confirms it
        seal = form.get("_seal", "")
        proofs = _files_asked(step)
        names = [name for name, _ in uploads]
        if set(names) - set(proofs) or len(set(names)) != len(names):
            raise BadRequestError("That file is not asked for.")
        # what was added goes again unless the action is done
        attempt = who.ctx.db.begin_nested() if uploads else None
        discard: list[Callable[[], None]] = []
        done = False
        received: datetime | None = None
        stopped: set[tuple[str, UUID, str]] = set()  # steps something is missing for
        try:
            values = chosen_answers(
                item,
                action,
                typed_own(
                    who.ctx,
                    item,
                    tuple(n for n in _asked_of(step) if n not in proofs),
                    _given(form),
                    who.ctx.db.get(item.model, record_id),
                ),
            )
            # only now, after the right and whose record it is, are they read
            for name, upload in uploads:
                road = record_files_road()
                if road is None or road.add is None or not _files_on(who):
                    raise NotFoundError("There is no such action.")
                made = road.add(
                    who.ctx,
                    item.code,
                    record_id,
                    _read([upload]),
                    partial(_still_theirs, who, item, record_id),
                )
                if road.discard is not None:
                    discard.append(road.discard(who.ctx, made))
                values[name] = str(made)
            works = (
                nullcontext()
                if step.works_out is None
                else calculated(
                    who.ctx,
                    action,
                    str(record_id),
                    {
                        n: v if isinstance(v, list) else "" if v is None else str(v)
                        for n, v in values.items()
                    },
                    step.works_out,
                )
            )
            with noting() as stopped, asking(seal), works, taking() as files:
                answer = run_shown(
                    who.ctx,
                    item.model,
                    action,
                    record_id,
                    key=Key("form", f"{who.person.id}:{token}"),
                    reason=form.get("reason", ""),
                    values=values,
                )
            # a repeat of a press keeps the file of the first one only
            done = answer.outcome == DONE
            if uploads and answer.outcome == REPEAT:
                received = answer.at
        except PreviewAsked as shown_first:  # before what it is a kind of
            pressed = {
                "preview": shown_first.preview,
                "differs": shown_first.differs,
                "url": who.url("act", code=code, record_id=record_id, action=action),
                "label": step.label,
                "fields": [
                    (name, value)
                    for name, value in form.items()
                    if name != "_seal" and not name.startswith("csrf")
                ],
            }
            return _record_page(who, item, record_id, pressed=pressed)
        except PreviewRefused:
            return _record_page(who, item, record_id, who.words["not_shown"])
        except (ActionRefused, ConflictError, FieldErrors) as refusal:
            if attempt is not None:  # before the page is read again
                attempt.rollback()
                attempt = None
            # after the step is undone, so that the company is told of it
            save_notes(who.ctx.db, who.ctx.tenant_id, stopped)
            return _record_page(who, item, record_id, _refused(refusal))
        finally:
            if attempt is not None and done:
                attempt.commit()
            else:
                if attempt is not None:
                    attempt.rollback()
                if not done:
                    for gone in discard:
                        gone()
        if received is not None:
            shown = load_display(who.ctx.db, who.ctx.tenant_id)
            day = received.astimezone(shown.timezone).strftime(shown.date_format)
            told = who.words["already_received"].replace("{day}", day)
            return _record_page(who, item, record_id, told)
        if files and isinstance(files[0], OutsidePage):
            return _render(
                who,
                "once.html",
                {
                    "label": step.label,
                    "link": files[0],
                    "back_url": who.url("record", code=code, record_id=record_id),
                },
            )
        if files and isinstance(files[0], ShownOnce):
            return _render(
                who,
                "once.html",
                {
                    "label": files[0].label,
                    "value": files[0].value,
                    "link": None,
                    "back_url": who.url("record", code=code, record_id=record_id),
                },
            )
        if files:
            return _given_file(files[0])
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    @router.post("/change/{code}/{record_id}", name="change", response_model=None)
    def change(
        code: str,
        record_id: UUID,
        form: dict[str, str] = Depends(_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        try:
            change_own(who.ctx, item, record_id, _given(form), form.get("version", ""))
        except (ConflictError, FieldErrors, RecordChanged) as refusal:
            return _record_page(who, item, record_id, _refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    @router.post(
        "/secret/{code}/{record_id}/{field}", name="secret", response_model=None
    )
    def secret(
        code: str,
        record_id: UUID,
        field: str,
        form: dict[str, str] = Depends(_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        try:
            give_secret(
                who.ctx,
                item,
                record_id,
                field,
                form.get("value", ""),
                again=form.get("again", ""),
                agreed=form.get("agreed") == "yes",
            )
        except (ConflictError, FieldErrors) as refusal:
            return _record_page(who, item, record_id, _refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    @router.post(
        "/line/{code}/{record_id}/{line_code}/{line_id}",
        name="line",
        response_model=None,
    )
    def line(
        code: str,
        record_id: UUID,
        line_code: str,
        line_id: UUID,
        form: dict[str, str] = Depends(_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        of = next((each for each in item.lines if each.code == line_code), None)
        rows, _ = _rows(who, item, record_id=record_id)
        owned: Any = None
        if of is not None and rows:
            owned = who.ctx.db.get(of.model, line_id)
        if (
            of is None
            or owned is None
            or getattr(owned, of.model.__kind__.parent) != record_id
        ):
            raise NotFoundError("There is no such line.")
        version = form.get("version", "")
        try:
            if form.get("remove"):
                remove_own(who.ctx, item, of, line_id, version)
            else:
                change_own(who.ctx, of, line_id, _given(form), version)
        except (ActionRefused, FieldErrors, RecordChanged) as refusal:
            return _record_page(who, item, record_id, _refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    def may_attach(code: str, record_id: UUID, who: _Asker = Depends(asker)) -> bool:
        """Asked before a byte of the file is read; the command asks again."""
        item = who.kind(code)
        if record_files_road() is None or not _files_on(who):
            return False
        try:
            _theirs(who, item, record_id, False)
        except (ActionNotFound, ActionRefused, ConflictError):
            return False
        return True

    async def upload_if(request: Request, allowed: bool = Depends(may_attach)) -> bytes:
        return await _upload(request) if allowed else b""

    @router.post("/attach/{code}/{record_id}", name="attach", response_model=None)
    def attach(
        code: str,
        record_id: UUID,
        content: bytes = Depends(upload_if),
        who: _Asker = Depends(asker),
        on: str = "",
        rec: UUID | None = None,
    ) -> Response:
        item = who.kind(code)
        road = record_files_road()
        if road is None or road.add is None or not _files_on(who):
            raise NotFoundError("There is no such page.")
        theirs = partial(_theirs, who, item, record_id)
        attempt = who.ctx.db.begin_nested()
        shown, shown_id = (who.kind(on), rec) if on and rec else (item, record_id)
        try:
            theirs(False)  # its own answer, before anything about the file
            made = road.add(who.ctx, item.code, record_id, [content], theirs)
            tell_own_file(who.ctx, item, record_id, made, added=True)
        except (ActionRefused, ConflictError) as refusal:
            attempt.rollback()
            return _record_page(who, shown, shown_id, _refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        attempt.commit()
        return RedirectResponse(
            who.url("record", code=shown.code, record_id=shown_id), status_code=303
        )

    @router.post("/mark/{code}/{record_id}/{file_id}", name="mark", response_model=None)
    def mark(
        code: str,
        record_id: UUID,
        file_id: UUID,
        audience: str,
        shown: int = 0,
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        if not _files_on(who):
            raise NotFoundError("There is no such page.")
        attempt = who.ctx.db.begin_nested()
        try:
            mark_own_file(who.ctx, item, record_id, file_id, audience, shown == 1)
        except (ActionRefused, ConflictError) as refusal:
            attempt.rollback()
            return _record_page(who, item, record_id, _refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        attempt.commit()
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    @router.post(
        "/detach/{code}/{record_id}/{file_id}", name="detach", response_model=None
    )
    def detach(
        code: str,
        record_id: UUID,
        file_id: UUID,
        who: _Asker = Depends(asker),
        on: str = "",
        rec: UUID | None = None,
    ) -> Response:
        item = who.kind(code)
        road = record_files_road()
        if road is None or road.remove is None or not _files_on(who):
            raise NotFoundError("There is no such page.")
        theirs = partial(_theirs, who, item, record_id)
        shown, shown_id = (who.kind(on), rec) if on and rec else (item, record_id)
        attempt = who.ctx.db.begin_nested()
        try:
            theirs(True)  # locked: what was sent in stays
            if not own_files_removable(who.ctx, item, record_id):
                raise ActionRefused("not_open")
            road.remove(who.ctx, item.code, record_id, file_id, theirs)
            tell_own_file(who.ctx, item, record_id, file_id, added=False)
        except (ActionRefused, ConflictError) as refusal:
            attempt.rollback()
            return _record_page(who, shown, shown_id, _refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        attempt.commit()
        return RedirectResponse(
            who.url("record", code=shown.code, record_id=shown_id), status_code=303
        )

    if audience == OWN:
        # what stays open to somebody suspended: said on the record (way_in)
        act.__dict__["way_in"] = _own_way_in

    @router.post("/do/{code}/{word}", name="do", response_model=None)
    def do(
        code: str,
        word: str,
        form: dict[str, str] = Depends(_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        attempt = who.ctx.db.begin_nested()
        try:
            do_own(
                who.ctx,
                item,
                word,
                (
                    form.get("latitude", ""),
                    form.get("longitude", ""),
                    form.get("accuracy", ""),
                ),
                form.get("shown", ""),
            )
        except (ActionRefused, ConflictError) as refusal:
            attempt.rollback()
            return _records_page(who, item, error=_refused(refusal))
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        attempt.commit()
        return RedirectResponse(who.url("records", code=code), status_code=303)

    @router.post("/answers/{code}/{record_id}", name="answer")
    def answer(
        code: str,
        record_id: UUID,
        given: dict[str, list[str]] = Depends(_answers),
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        if not _forms_on(who):
            raise NotFoundError("There is no such page.")
        key = next(iter(given.pop("submission_key", [])), "")
        try:
            answer_form(who.ctx, item, record_id, given, key)
        except ActionNotFound:
            raise NotFoundError("There is no such page.") from None
        except (ActionRefused, ConflictError) as refusal:
            return _record_page(who, item, record_id, _refused(refusal))
        return RedirectResponse(
            who.url("record", code=code, record_id=record_id), status_code=303
        )

    @router.post("/paper/{code}/{record_id}/{paper}", name="paper")
    def take(
        code: str,
        record_id: UUID,
        paper: str,
        form: dict[str, str] = Depends(_form),
        who: _Asker = Depends(asker),
    ) -> Response:
        item = who.kind(code)
        if not _rows(who, item, record_id=record_id)[0]:
            raise NotFoundError("The record is not there.")
        try:
            given = paper_of(who.ctx, item, paper, record_id, form)
        except ActionNotFound:
            raise NotFoundError("There is no such file.") from None
        except FieldErrors as wrong:
            return _record_page(who, item, record_id, _refused(wrong))
        except (ActionRefused, ConflictError) as refusal:
            return _record_page(who, item, record_id, _refused(refusal))
        return _given_file(given)

    @router.get("/files/{code}", name="file", response_model=None)
    def file(code: str, who: _Asker = Depends(asker)) -> Response:
        item = who.kind(code)
        if not _said(item, audience).files:
            raise NotFoundError("There is no such file.")
        made = kernel_export_road(
            who.ctx, item.data, file_type="csv", person_id=who.person.id
        )
        return Response(
            made.body, headers={**made.headers, "Cache-Control": "no-store"}
        )

    return router
