#!/usr/bin/env python3
"""Every question the applications can ask of their declared data is built, and
none is sent. A question the product's own reader refuses is a finding.

Each app is loaded from its declarations, in a process of its own. A stand-in
session compiles each statement and answers nothing, and the product's own
functions are asked:

* staff: every declared list (rows, chosen rows, tabs, cards, every order and
  filter, the search, the file), every data object on the list and file roads,
  the forms and record page of every record kind, every choice box, every
  ledger dimension;
* staff again, holding only the right that opens the page (data, list, export,
  change): whoever lacks a "sees all" is asked through the owner's condition.
  What needs a further right is not offered to them and not asked;
* staff a third time, with every right but the "sees all" ones, so that the
  owner's condition is asked together with the further filters and columns;
* the portal, as each audience a kind is shown to: list, record page, lines,
  count, what waits, totals, choice boxes and file;
* every shown line of a shown parent: it must be able to give a row. A line
  whose parent isn't shown to that audience at all is named, not judged.

A statement that can't be composed is a finding, as a refusal is, and so is
every error that is not one of the product's own refusals.

What the pages themselves would give is given: the asking person and their
company are the only stored records, what they hold is what the question says
they hold, data for a period is also asked for a past month, and a filter whose
choices are stored records is asked with a made-up one (counted apart). A
question one app can't ask because it installs no ports is named with the app
that asks it.

A question that can't be built without stored records is counted by name as not
judged, never as passed, with what it needs. A data code written in the source
that no declaration names is a finding too.

    python scripts/questions_build.py [root]     exit 1 on a finding
"""

from __future__ import annotations

import ast
import json
import os
import re
import runpy
import secrets
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final
from uuid import uuid4

ROOT: Final = Path(__file__).resolve().parents[1]
#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
_MARK: Final = "@@questions "
#: Who asks in the second and third round.
_ONE_RIGHT: Final = "staff, one right"
_OWN_ONLY: Final = "staff, own only"
_DAY: Final = "2026-01-01"
#: A period that is over.
_PERIOD: Final = (date(2026, 1, 1), date(2026, 1, 31))
#: The product's own refusals, by name; with "...NotInstalled" (a port the app
#: has not wired). Every other error is a finding.
_REFUSALS: Final = frozenset(
    {
        "SaidRefusal",
        "QueryRefused",
        "ExportRefused",
        "PermissionRefused",
        "NotKept",
        "InvalidQuery",
        "ExportLimitUnknown",
    }
)
#: What only a database holds, by the data and words of the refusal.
_NEEDS_STORED: Final = {
    ("accounting.return_figures", "not closed"): "the closed books of a period",
    ("banking.bank_file_lines", "one bank file"): (
        "the stored lines of one bank file, taken by its own road"
    ),
    ("people.headcount", "country is not set"): "the company's stored country",
}
#: Who is asking and what they hold, for the product's one rights decision.
_ASKING: Final = SimpleNamespace(person=None, tenant=None, rights=frozenset())
#: Calls that name a data object, and where the code stands among the arguments.
_BY_NAME: Final = {
    "read_data": 1,
    "record_choices": 1,
    "record_title": 1,
    "seen_records": 1,
    "dataset_for": 1,
    "installed_record": 0,
    "find_dataset": 0,
}


# --- in the process of one app -------------------------------------------------


class _Answer:
    """What the stand-in session answers: nothing, in every shape asked."""

    def __init__(self, width: int = 1) -> None:
        self.width = width

    def __iter__(self) -> Iterator[Any]:
        return iter(())

    def all(self) -> list[Any]:
        return []

    def mappings(self) -> _Answer:
        return self

    def scalars(self) -> _Answer:
        return self

    def tuples(self) -> _Answer:
        return self

    def unique(self) -> _Answer:
        return self

    def first(self) -> None:
        return None

    def one_or_none(self) -> None:
        return None

    def scalar_one_or_none(self) -> None:
        return None

    def scalar(self) -> None:
        return None

    def scalar_one(self) -> int:
        return 0

    def one(self) -> tuple[int, ...]:
        return (0,) * self.width


class _Savepoint:
    def __init__(self, open_: list[_Savepoint]) -> None:
        self.open = open_
        self.is_active = True
        open_.append(self)

    def __enter__(self) -> _Savepoint:
        return self

    def __exit__(self, *_: object) -> None:
        self._end()

    def _end(self) -> None:
        self.is_active = False
        if self in self.open:
            self.open.remove(self)

    commit = rollback = close = _end


class _Session:
    """Compiles what it is given and sends nothing."""

    is_active = True

    def __init__(self) -> None:
        from sqlalchemy.dialects import postgresql

        self.dialect = postgresql.dialect()
        self.info: dict[Any, Any] = {}
        self.savepoints: list[_Savepoint] = []

    def execute(self, statement: Any, *_: Any, **__: Any) -> _Answer:
        if not hasattr(statement, "compile"):
            return _Answer()
        statement.compile(dialect=self.dialect)
        return _Answer(len(getattr(statement, "selected_columns", ()) or (1,)))

    def scalar(self, statement: Any, *_: Any, **__: Any) -> None:
        self.execute(statement)

    def scalars(self, statement: Any, *_: Any, **__: Any) -> _Answer:
        return self.execute(statement)

    def get(self, model: Any = None, ident: Any = None, **__: Any) -> Any:
        # who holds what is asked of the organisation's own row, and pages ask
        # for the person signed in
        name = getattr(model, "__name__", "")
        if name == "Tenant":
            return model(id=ident, slug="asked", name="Asked")
        if name == "Party" and ident == _ASKING.person:
            return _asker(model)
        return None

    def connection(self, *_: Any, **__: Any) -> _Session:
        return self

    def exec_driver_sql(self, *_: Any, **__: Any) -> _Answer:
        return _Answer()

    def get_bind(self, *_: Any, **__: Any) -> Any:
        return SimpleNamespace(dialect=self.dialect)

    def get_transaction(self) -> Any:
        return self

    def begin_nested(self) -> Any:
        return _Savepoint(self.savepoints)

    def get_nested_transaction(self) -> Any:
        return self.savepoints[-1] if self.savepoints else None

    def add(self, *_: Any) -> None:
        pass

    def flush(self, *_: Any) -> None:
        pass


def _asker(model: Any) -> Any:
    """The one stored person: the one asking."""
    from dotmac_kernel.models import PartyType

    return model(
        id=_ASKING.person,
        tenant_id=_ASKING.tenant,
        party_type=PartyType.person,
        display_name="Asked",
        is_active=True,
    )


def _stored_rights(db: Any, *, tenant: Any, party: Any, codes: Any) -> frozenset[str]:
    """What the question says its person holds, where the product asks the
    stored roles again. A code nobody declares is refused as there."""
    from dotmac_kernel.permissions import active_permissions

    catalogue = active_permissions()
    wanted = tuple(codes)
    for code in wanted:
        catalogue.require(code)
    if party.id != _ASKING.person:
        return frozenset()
    return frozenset(wanted) & _ASKING.rights


class _Asked:
    """The questions of one app, and what became of each."""

    def __init__(self) -> None:
        self.refused: list[str] = []
        self.findings: set[tuple[str, str, str, str]] = set()
        self.not_judged: set[tuple[str, str, str, str]] = set()
        self.judged: dict[str, int] = {}
        #: ``(kind, audience)`` of the portal asked here.
        self.shown: set[tuple[str, str]] = set()
        #: ``(data, audience)``: empty, as its parent isn't shown to them.
        self.empty: set[tuple[str, str]] = set()
        #: ``(kind, road, audience)`` built here.
        self.built: set[tuple[str, str, str]] = set()
        #: Filters asked with a made-up choice, theirs being stored records.
        self.made_up: set[tuple[str, str, str]] = set()

    def listen(self) -> None:
        """Every refusal of the reader is heard, also one its caller swallows."""
        from dotmac_kernel.dataset_query import QueryRefused, _QueryReader

        def heard(original: Callable[..., Any]) -> Callable[..., Any]:
            def asked(*args: Any, **more: Any) -> Any:
                try:
                    return original(*args, **more)
                except QueryRefused as said:
                    self.refused.append(str(said))
                    raise

            return asked

        for name in (
            "page",
            "count",
            "screen",
            "tab_counts",
            "figure",
            "series",
            "filtered_query",
        ):
            setattr(_QueryReader, name, heard(getattr(_QueryReader, name)))

    def ask(self, kind: str, road: str, audience: str, call: Callable[[], Any]) -> Any:
        self.refused.clear()
        found, failed, broke = None, "", False
        try:
            found = call()
        except Exception as error:
            if os.environ.get("QUESTIONS_TRACE") == kind:
                traceback.print_exc()
            name = type(error).__name__
            broke = name not in _REFUSALS and not name.endswith("NotInstalled")
            word = getattr(error, "word", None)
            words = " ".join(str(word.default if word else error).split())
            # an object's address would make one finding of each app
            words = re.sub(r" at 0x[0-9a-f]+", "", words)[:160]
            failed = f"{type(error).__name__}: {words}"
        if broke:  # no refusal: the product, or its owner's rule, is broken
            self.refused.append(failed)
        if self.refused:
            self.findings.add((kind, road, audience, self.refused[0]))
        elif failed:
            self.not_judged.add((kind, road, audience, failed))
        else:
            self.judged[audience] = self.judged.get(audience, 0) + 1
            self.built.add((kind, road, audience))
        return found


def _typed_value(kind: str) -> str | None:
    """A value by the kind of box, for a reader that declares no filters."""
    return {"date": _DAY, "record": str(uuid4()), "text": "words"}.get(kind)


def _sample(data: Any, source: Any, column: Any, ran: Any) -> str | None:
    """A value the filter takes; ``None`` where only stored records give one."""
    from datetime import date, datetime
    from decimal import Decimal
    from uuid import UUID

    from dotmac_kernel.datasets import NONE_VALUE

    if source.id_set:
        return str(NONE_VALUE)
    if source.values:
        return str(source.values[0])
    if column is not None and column.choices:
        return str(column.choices[0][0])
    declared = getattr(data.reader, "filters", {}).get(source.name)
    if declared is None:
        return _typed_value(column.type.value if column is not None else "record")
    if declared.kind == "among":
        return _taken(declared, ran)
    if declared.kind != "equals":
        return None
    held = data.reader.fields[declared.fields[0]].expression.type
    if choices := getattr(held, "enums", None):
        return str(choices[0])
    try:
        kind = held.python_type
    except NotImplementedError:
        return None
    return {
        UUID: str(uuid4()),
        str: "words",
        int: "1",
        float: "1",
        Decimal: "1",
        bool: "true",
        date: "2026-01-01",
        datetime: "2026-01-01",
    }.get(kind)


def _taken(declared: Any, ran: Any) -> str | None:
    """A value the owner of an ``among`` reads."""
    from dotmac_kernel.cache import TenantScope

    for value in (str(uuid4()), "yes", _DAY, "1"):
        who = (ran.person,) if declared.of_viewer else ()
        try:
            declared.ids(TenantScope(ran.tenant), value, *who)
        except ValueError:
            continue
        except Exception:  # said by the question itself, where ``ask`` judges it
            return value
        return value
    return None


class _App:
    def __init__(self, asked: _Asked, app: Any) -> None:
        from dotmac_kernel import dataset_query
        from dotmac_kernel.permissions import active_permissions

        self.asked = asked
        self.app = app
        self.db: Any = _Session()
        self.person = uuid4()
        if dataset_query._served is None:
            dataset_query.install_this_organisation(uuid4())
        self.tenant = dataset_query._served
        self.rights = frozenset(active_permissions().codes())
        _ASKING.person, _ASKING.tenant = self.person, self.tenant
        #: Who of staff is asking: every right, one, or all but "sees all".
        self.who = "staff"
        #: ``(list, filter)`` offered a choice to who holds every right.
        self.had_choices: set[tuple[str, str]] = set()

    def sees_all(self) -> frozenset[str]:
        """Every right that says "sees all" of some data or list."""
        from dotmac_kernel.contributions import installed_datasets

        readers: list[Any] = [data.reader for data in installed_datasets()]
        readers += [spec.reader for spec in self.app.state.list_registry.lists()]
        found = {getattr(data, "sees_all", None) for data in installed_datasets()}
        found |= {getattr(reader, "sees_all", None) for reader in readers}
        return frozenset(right for right in found if right)

    def holds(self, *needed: str | None) -> frozenset[str]:
        """Every right; in the second round these alone; in the third these and
        every other but the "sees all" ones. What opens a page is never taken
        away, also where it says "sees all" of other data."""
        if self.who == _ONE_RIGHT:
            return frozenset(right for right in needed if right)
        if self.who == _OWN_ONLY:
            return (self.rights - self.sees_all()) | {r for r in needed if r}
        return self.rights

    def context(self, audience: str, *needed: str | None) -> Any:
        from dotmac_kernel.doctype_resource import audience_rights
        from dotmac_kernel.lists import ListContext

        held = (
            self.holds(*needed)
            if audience == "staff"
            else self.rights | audience_rights(audience)
        )
        _ASKING.rights = held
        return ListContext(
            db=self.db,
            tenant_id=self.tenant,
            actor=SimpleNamespace(id=self.person, tenant_id=self.tenant),
            actor_id=str(self.person),
            now=datetime.now(UTC),
            permissions=held,
            audience=audience,
        )

    # --- staff ---

    def lists(self) -> None:
        for spec in self.app.state.list_registry.lists():
            self._list(spec)

    def _list(self, spec: Any) -> None:
        from dotmac_kernel.datasets import Use, Viewer
        from dotmac_kernel.lists import filter_options
        from dotmac_ui.lists import ListQuery

        reader: Any = spec.reader
        ctx = self.context("staff", spec.read, spec.export_permission)
        code = spec.code

        def ask(road: str, call: Callable[[], Any]) -> Any:
            return self.asked.ask(code, road, self.who, call)

        data = _data(code)
        known = self.app.state.wording_registry.catalogue_map().get(spec.columns)
        first = (known and known[1].default_sort) or (data.order[0] if data else "id")

        def offered(*names: str) -> bool:
            """Whether this person is offered the filters ``names``."""
            declared = {f.name for f in data.filters} if data else set()
            return all(
                ctx.can(right)
                for name in names
                if name in declared
                for right in data.filter_rights(name)
            )

        def query(**more: Any) -> Any:
            """The list's own query, as the shared route makes it."""
            said = {
                "definition": SimpleNamespace(),
                "search": None,
                "filters": (),
                "sort_by": first,
                "sort_dir": "asc",
                "page": 1,
                "per_page": 25,
            }
            return ListQuery(**{**said, **more})

        ask("list: count", lambda: reader.count(ctx, query()))
        ask("list: rows", lambda: reader.page(ctx, query()))
        ask("list: chosen rows", lambda: reader.records(ctx, [str(uuid4())]))
        ask("list: all ids", lambda: reader.ids(ctx, query(), limit=5))
        if hasattr(reader, "declared"):
            declared = ask("list: columns and filters", lambda: reader.declared(ctx))
        else:
            declared = None
        columns, filters, tabs = declared or ((), spec.filters, spec.tabs)
        tabs = [t for t in tabs if offered(*t.filters)]
        if tabs and hasattr(reader, "tab_counts"):
            ask(
                "list: tabs",
                lambda: reader.tab_counts(ctx, query(), [t.filters for t in tabs]),
            )
        for card in spec.cards:
            if not card.unseen and offered(*card.filters) and hasattr(reader, "figure"):
                ask("list: card", lambda card=card: reader.figure(ctx, query(), card))
        by_name = {c.name: c for c in data.columns} if data else {}
        for column in columns:
            said = by_name.get(column.key)
            if said is not None and said.permission and not ctx.can(said.permission):
                continue
            if column.sortable:
                for way in ("asc", "desc"):
                    ask(
                        f"list: ordered by {column.key} {way}",
                        lambda c=column, way=way: reader.page(
                            ctx, query(sort_by=c.key, sort_dir=way)
                        ),
                    )
        sources = {f.name: f for f in data.filters} if data else {}
        for flt in filters:
            if not offered(flt.key):
                continue
            source = sources.get(flt.key)
            options = ()
            if flt.options is not None:
                options = ask(
                    f"filter box {flt.key}",
                    lambda flt=flt: filter_options(ctx, flt),
                )
            value = options[0][0] if options else None
            if source is not None and (source.id_set or value is None):
                value = _sample(data, source, by_name.get(flt.key), self)
            elif value is None and source is None:
                value = _typed_value(flt.kind)
            if options:
                if self.who == "staff":
                    self.had_choices.add((code, flt.key))
            elif value is None and options == () and callable(flt.options):
                if (code, flt.key) in self.had_choices:
                    continue  # no choice is offered to this person
                value = str(uuid4())  # a stored choice: any record's key
                self.asked.made_up.add((code, f"list: filter {flt.key}", self.who))
            if value is None:
                self.asked.not_judged.add(
                    (code, f"list: filter {flt.key}", self.who, "needs a stored value")
                )
                continue
            ask(
                f"list: filter {flt.key}",
                lambda f=flt, v=value: reader.page(ctx, query(filters=((f.key, v),))),
            )
        if data is not None and any(f.free_text for f in data.filters):
            ask("list: search", lambda: reader.page(ctx, query(search="words")))
        offers_file = spec.export_permission and data is not None
        if offers_file and not any(data.allows(c.name, Use.FILE) for c in data.columns):
            # the button is there and the press always refuses
            self.asked.findings.add(
                (code, "list: file", self.who, "no field is marked for a file")
            )
        elif offers_file:

            def file_of(given: Any, _data_asked: Any, **said: Any) -> None:
                from dotmac_kernel.cache import TenantScope
                from dotmac_kernel.datasets import DatasetQuery

                viewer = Viewer(self.person, given.can, "staff", db=self.db)
                wanted = dict.fromkeys(
                    (
                        str(_data_asked.key),
                        *(
                            c.name
                            for c in _data_asked.columns
                            if c.name in said["fields"]
                            and (c.permission is None or given.can(c.permission))
                        ),
                    )
                )
                made = DatasetQuery(
                    viewer,
                    tuple(wanted),
                    said["filters"],
                    None,
                    500,
                    road=Use.FILE,
                )
                _data_asked.reader.page(self.db, TenantScope(self.tenant), made)

            ask(
                "list: file",
                lambda: reader.export(
                    ctx,
                    query(),
                    file_type="csv",
                    person_id=self.person,
                    columns=tuple(
                        c.name
                        for c in data.columns
                        if c.permission is None or ctx.can(c.permission)
                    ),
                    picked=(),
                    ids=(),
                    road=file_of,
                ),
            )

    def data_objects(self) -> None:
        """Every data object on the list and file roads: reports and saved
        files ask these, also where no list is declared."""
        from dotmac_kernel.cache import TenantScope
        from dotmac_kernel.contributions import installed_datasets
        from dotmac_kernel.datasets import DatasetQuery, Use, Viewer

        scope = TenantScope(self.tenant)
        for data in installed_datasets():
            ctx = self.context("staff", data.permission)
            viewer = Viewer(self.person, ctx.can, "staff", db=self.db)
            for road, name in ((Use.LIST, "data: list"), (Use.FILE, "data: file")):
                columns = tuple(
                    c.name
                    for c in data.columns
                    if (c.name == data.key or data.allows(c.name, road))
                    and (c.permission is None or ctx.can(c.permission))
                )
                if not columns:
                    continue
                made = [(name, DatasetQuery(viewer, columns, {}, None, 25, road=road))]
                if data.dated:
                    first, last = _PERIOD
                    for_period = replace(
                        made[0][1], period_start=first, period_end=last
                    )
                    made.append((f"{name}, a past period", for_period))
                for said, question in made:
                    self.asked.ask(
                        data.code,
                        said,
                        self.who,
                        lambda d=data, q=question: d.reader.page(self.db, scope, q),
                    )

    def kinds(self) -> None:
        from dotmac_kernel.cache import TenantScope
        from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
        from dotmac_kernel.doctype_resource import all_resources

        scope = TenantScope(self.tenant)
        for item in all_resources():
            data = _data(item.data.code)
            if data is None:
                continue  # its module isn't composed
            for road, name in (
                (Use.PAGE, "record page"),
                (Use.CHANGE, "change form"),
            ):
                ctx = self.context(
                    "staff",
                    data.permission,
                    item.model.__kind__.change if road == Use.CHANGE else None,
                )
                viewer = Viewer(self.person, ctx.can, "staff", db=self.db)
                marked = tuple(
                    c.name
                    for c in data.columns
                    if data.allows(c.name, road)
                    and (c.permission is None or ctx.can(c.permission))
                )
                if not data.marked or not marked:
                    continue
                made = DatasetQuery(
                    viewer,
                    tuple(dict.fromkeys((str(data.key), *marked))),
                    {},
                    None,
                    1,
                    ids=(str(uuid4()),),
                    road=road,
                )
                self.asked.ask(
                    data.code,
                    name,
                    self.who,
                    lambda d=data, q=made: d.reader.page(self.db, scope, q),
                )

    def choice_boxes(self) -> None:
        from dotmac_kernel.contributions import installed_datasets
        from dotmac_kernel.doctype_resource import all_resources
        from dotmac_kernel.page_lookups import record_choices

        codes = {item.data.code for item in all_resources()}
        for data in installed_datasets():
            codes.update(c.record for c in data.columns if c.record)
            codes.update(f.record for f in data.filters if f.record)
        for code in sorted(codes):
            data = _data(code)
            if data is None or data.key is None:
                continue
            ctx = self.context(
                "staff",
                data.permission,
                *(c.permission for c in data.columns if c.name in data.named_by),
            )
            for road, words in (("choice box", ""), ("choice box search", "words")):
                self.asked.ask(
                    code,
                    road,
                    self.who,
                    lambda c=code, w=words, x=ctx: record_choices(x, c, w),
                )

    def dimensions(self) -> None:
        try:
            from dotmac_accounting import dimensions
        except ImportError:
            return
        from dotmac_kernel.contributions import installed_datasets

        for data in installed_datasets():
            if dimensions._followable(data.code) is None:
                continue
            self.asked.ask(
                data.code,
                "ledger dimension",
                "staff",
                lambda d=data: dimensions._records(self.db, self.tenant, d),
            )

    # --- what stands under a parent ---

    def empty_lines(self) -> None:
        """A shown line of a shown parent can give a row: one of its parents is
        seen by whom the line is shown to."""
        from dotmac_kernel import datasets
        from dotmac_kernel.cache import TenantScope
        from dotmac_kernel.contributions import installed_datasets
        from dotmac_kernel.dataset_query import _ids_seen, _listing
        from dotmac_kernel.datasets import Viewer

        scope = TenantScope(self.tenant)
        for data in installed_datasets():
            reader: Any = data.reader
            for said in getattr(reader, "shown_to", ()):
                audience = said.audience
                parents = [code for _, code in reader.seen]
                if not parents:
                    continue
                if audience != datasets.OWN and audience not in datasets._accounts:
                    continue
                shown = [
                    code
                    for code in parents
                    if any(
                        d.reader._shown(audience)
                        for d in (_listing(code) or (None, ()))[1]
                    )
                ]
                if reader._held_by_name(Viewer(self.person, bool, audience)):
                    continue  # theirs by holding it, whoever sees the parent
                if not shown:
                    self.asked.empty.add((data.code, audience))
                    continue
                ctx = self.context(audience)
                viewer = Viewer(self.person, ctx.can, audience, db=self.db)

                def rows(shown: list[str] = shown, viewer: Any = viewer) -> None:
                    if not any(_ids_seen(code, scope, viewer) for code in shown):
                        self.asked.refused.append(
                            "no row can ever be given: no list shows them "
                            f"their {' or '.join(shown)}"
                        )

                self.asked.ask(data.code, "portal shown lines", audience, rows)

    # --- the portal ---

    def portal(self) -> int:
        from dotmac_kernel import datasets
        from dotmac_kernel.doctype_resource import shown_resources

        pairs = 0
        for audience in sorted({*datasets.OTHERS, datasets.OWN}):
            shown = shown_resources(audience)
            if not shown:
                continue
            try:
                from dotmac_portal import web
            except ImportError:
                return pairs
            for item in shown:
                pairs += 1
                if audience != datasets.OWN and audience not in datasets._accounts:
                    self.asked.not_judged.add(
                        (item.code, "portal", audience, "this app binds no accounts")
                    )
                    continue
                self.asked.shown.add((item.code, audience))
                above = {r.model.__kind__.code for r in shown}
                self._shown(web, item, audience, above)
        return pairs

    def _shown(self, web: Any, item: Any, audience: str, above: set[str]) -> None:
        from dotmac_kernel import dataset_export
        from dotmac_kernel.cache import TenantScope
        from dotmac_kernel.datasets import DatasetQuery

        ctx = self.context(audience)
        person = SimpleNamespace(id=self.person, read_only=False, on_behalf_of=None)
        request = SimpleNamespace(query_params={}, state=SimpleNamespace())
        asker = web._Asker(request, ctx, person, audience)
        said = web._said(item, audience)
        scope = TenantScope(self.tenant)

        def ask(road: str, call: Callable[[], Any]) -> None:
            self.asked.ask(item.code, f"portal {road}", audience, call)

        ask("list", lambda: web._rows(asker, item))
        ask("record page", lambda: web._rows(asker, item, record_id=uuid4()))
        if web._parent(item)[1] in above:  # listed on that record's page
            ask("under its record", lambda: web._rows(asker, item, under=uuid4()))
        every = DatasetQuery(asker.viewer, ("id",), {}, None, 1)
        ask("count", lambda: item.data.reader.count(self.db, scope, every))
        ask("what waits", lambda: web._waiting_of(asker, item, {}))
        ask("totals", lambda: web._totals(asker, item))
        if item.lines:
            from unittest.mock import MagicMock

            ask("lines", lambda: web._lines(asker, item, uuid4(), MagicMock()))
        for road, names in (("create boxes", said.creates), ("boxes", said.changes)):
            if names:
                ask(road, lambda n=names: web._inputs(ctx, item, n, None))
        if said.files:
            ask(
                "file",
                lambda: dataset_export.export_dataset(
                    ctx,
                    item.data,
                    file_type="csv",
                    person_id=self.person,
                    audience=audience,
                    snapshot=lambda: nullcontext(self.db),
                ),
            )


def _data(code: str) -> Any:
    from dotmac_kernel.contributions import installed_datasets

    return next((d for d in installed_datasets() if d.code == code), None)


def _load(name: str) -> Any:
    """The app, from its declarations. Compiled parts are not built here."""
    import importlib
    import importlib.abc
    import importlib.util
    import logging
    from unittest.mock import MagicMock

    class _Native(importlib.abc.MetaPathFinder, importlib.abc.Loader):
        def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
            if name.startswith("dotmac_") and name.endswith("._native"):
                return importlib.util.spec_from_loader(name, self)
            return None

        def create_module(self, spec: Any) -> Any:
            return MagicMock(__spec__=spec, __name__=spec.name, __path__=[])

        def exec_module(self, module: Any) -> None:
            pass

    logging.disable(logging.CRITICAL)
    sys.meta_path.insert(0, _Native())
    from dotmac_kernel import action_preview, dataset_export, display
    from dotmac_kernel.module_choice import assume_released_when_unread

    # The company's zone and a file's snapshot are stored; nothing is stored here.
    display.company_zone = lambda db, tenant_id: UTC
    dataset_export.snapshot_refusal = lambda db, tenant_id: ""
    # A filter that looks something up asks in a session that can't write; this
    # one writes nothing at all.
    action_preview.work_out = lambda ctx, run, *a, **more: run()
    # Where the product asks the stored roles again: the one decision.
    deps = importlib.import_module("dotmac_kernel.deps")
    deps.authorized_codes = _stored_rights
    assume_released_when_unread()
    app = importlib.import_module(name).app
    try:
        from dotmac_approvals import grants
    except ImportError:
        return app
    from dotmac_kernel.models import Party

    grants.KernelPeople._person = lambda self, person_id: (
        _asker(Party) if person_id == _ASKING.person else None
    )
    return app


def _one_app(name: str) -> None:
    app = _load(name)
    from dotmac_kernel.contributions import installed_datasets, loaded_modules
    from dotmac_kernel.datasets import installed_record

    asked = _Asked()
    asked.listen()
    ran = _App(asked, app)
    ran.lists()
    ran.data_objects()
    ran.kinds()
    ran.choice_boxes()
    ran.dimensions()
    ran.empty_lines()
    pairs = ran.portal()
    for who in (_ONE_RIGHT, _OWN_ONLY):
        ran.who = who
        ran.lists()
        ran.data_objects()
        ran.kinds()
        ran.choice_boxes()
    modules = loaded_modules()
    declared = installed_datasets()
    named: set[tuple[str, str]] = set()
    for data in declared:
        named.update(
            (c.record, f"{data.code}.{c.name}") for c in data.columns if c.record
        )
        named.update(
            (f.record, f"{data.code}:{f.name}") for f in data.filters if f.record
        )
        named.update((r.dataset, f"{data.code}.{r.name}") for r in data.related)
    # a link may say ``module.kind``: judged by the product's own lookup
    found = [code for code, _ in named if installed_record(code)]
    print(
        _MARK
        + json.dumps(
            {
                "findings": sorted(asked.findings),
                "not_judged": sorted(asked.not_judged),
                "built": sorted(asked.built),
                "made_up": sorted(asked.made_up),
                "judged": asked.judged,
                "pairs": pairs,
                "shown": sorted(asked.shown),
                "codes": sorted({*(d.code for d in declared), *found}),
                "empty": sorted(asked.empty),
                "running": sorted(modules.codes),
                "absent": sorted(modules.absent),
                "named": sorted(named),
            }
        )
    )


# --- over all the apps ---------------------------------------------------------


def names_in_source(root: Path) -> list[tuple[str, str]]:
    """``(data code, where)`` of every call that names a data object in words."""
    found = []
    folders = [*sorted((root / "packages").glob("*/src")), root / "app"]
    for folder in (*folders, root / "example_control"):
        for path in sorted(folder.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            constants = {
                target.id: node.value.value
                for node in tree.body
                if isinstance(node, ast.Assign | ast.AnnAssign)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                for target in getattr(node, "targets", [getattr(node, "target", None)])
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                called = getattr(node.func, "attr", getattr(node.func, "id", ""))
                place = _BY_NAME.get(str(called))
                if place is None or len(node.args) <= place:
                    continue
                said = node.args[place]
                if isinstance(said, ast.Name):
                    code = constants.get(said.id)
                else:
                    code = said.value if isinstance(said, ast.Constant) else None
                if isinstance(code, str):
                    where = f"{path.relative_to(root)}:{node.lineno} {called}"
                    found.append((code, where))
    return found


def _worst(finding: tuple[str, str, str, str]) -> tuple[Any, ...]:
    kind, road, audience, _ = finding
    first = ("portal list", "portal record page", "list: count", "list: rows")
    place = first.index(road) if road in first else len(first)
    return (audience == "staff", place, road, kind, audience)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ["--app"]:
        _one_app(arguments[1])
        return 0
    started = time.monotonic()
    root = Path(arguments[0]).resolve() if arguments else ROOT
    paths = [str(root), *(str(p) for p in sorted((root / "packages").glob("*/src")))]
    env = {
        "GIT_NO_LAZY_FETCH": "1",
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(paths),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "DATABASE_URL": "postgresql+psycopg://x:x@localhost:1/x",
        # list cursors are signed; this one lives as long as the check
        "SESSION_HASH_SECRET": secrets.token_urlsafe(48),
    }
    running = [
        (
            app,
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--app", app],
                env=env,
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ),
        )
        for app in _composed("main", root)
    ]
    findings: dict[tuple[str, str, str, str], list[str]] = {}
    not_judged: set[tuple[str, str, str, str]] = set()
    judged: dict[str, int] = {}
    codes: set[str] = set()
    modules: set[str] = set()
    running_modules: set[str] = set()
    named: set[tuple[str, str]] = set()
    shown: set[tuple[str, str]] = set()
    empty: set[tuple[str, str]] = set()
    built: dict[tuple[str, str, str], str] = {}
    made_up: set[tuple[str, str, str]] = set()
    unwired: dict[tuple[str, str, str, str], list[str]] = {}
    pairs, broken = 0, 0
    for app, process in running:
        out, err = process.communicate()
        line = next((x for x in out.splitlines() if x.startswith(_MARK)), "")
        if process.returncode or not line:
            broken += 1
            print(f"{app}: NOT judged, it did not load or the check failed")
            print("\n".join(err.splitlines()[-12:]))
            continue
        said = json.loads(line[len(_MARK) :])
        for each in said["findings"]:
            findings.setdefault(tuple(each), []).append(app)
        for each in said["not_judged"]:
            not_judged.add(tuple(each))
            if "PortsNotInstalled" in each[3]:
                unwired.setdefault(tuple(each), []).append(app)
        for each in said["built"]:
            built.setdefault(tuple(each), app)
        made_up.update(tuple(each) for each in said["made_up"])
        for audience, many in said["judged"].items():
            judged[audience] = judged.get(audience, 0) + many
        pairs = max(pairs, said["pairs"])
        shown.update(tuple(each) for each in said["shown"])
        empty.update(tuple(each) for each in said["empty"])
        codes.update(said["codes"])
        running_modules.update(said["running"])
        modules.update(said["running"], said["absent"])
        named.update(tuple(each) for each in said["named"])
    for code, where in sorted({*named, *names_in_source(root)}):
        module = code.partition(".")[0]
        # a module that runs nowhere here may declare it
        if code in codes or (module in modules and module not in running_modules):
            continue
        if not broken:
            key = (code, "a name nobody declares", "-", where)
            findings[key] = []
    # a pair one app can't ask and another does is judged
    not_judged = {
        each
        for each in not_judged
        if each[1] != "portal" or (each[0], each[2]) not in shown
    }
    # an app that wires no ports can't ask; another app with them does
    elsewhere = {
        each: ", ".join(apps)
        for each, apps in unwired.items()
        if (each[0], each[1], each[2]) in built
    }
    # data that wants a period refuses without one: the question with one says
    # what became of it
    asked_with = {(k, r, a) for k, r, a, _ in (*not_judged, *findings)}
    periods, repeated = set(), set()
    for each in not_judged:
        if not each[1].startswith("data: "):
            continue
        with_one = (each[0], f"{each[1]}, a past period", each[2])
        if with_one in built:  # only the period differs, so it was the period
            periods.add(each)
        elif with_one in asked_with and "period" in each[3]:
            repeated.add(each)
    not_judged -= periods | repeated | set(elsewhere)
    # the later rounds name only what an earlier one did not find
    seen: set[tuple[str, str, str]] = set()
    kept = {}
    for who in ("staff", _ONE_RIGHT, _OWN_ONLY):
        mine = {key: apps for key, apps in findings.items() if key[2] == who}
        kept.update(
            (key, apps)
            for key, apps in mine.items()
            if (key[0], key[1], key[3]) not in seen
        )
        seen |= {(key[0], key[1], key[3]) for key in mine}
    others = ("staff", _ONE_RIGHT, _OWN_ONLY)
    kept.update((k, a) for k, a in findings.items() if k[2] not in others)
    findings = kept
    for finding in sorted(findings, key=_worst):
        kind, road, audience, sentence = finding
        print(f"refused: {kind} | {road} | {audience} | {sentence}")
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for kind, road, audience, why in sorted(not_judged):
        grouped.setdefault((kind, audience, why), []).append(road)
    for (kind, audience, why), roads in sorted(grouped.items()):
        many = f"{roads[0]} and {len(roads) - 1} more" if roads[1:] else roads[0]
        needs = next(
            (n for (k, part), n in _NEEDS_STORED.items() if k == kind and part in why),
            "",
        )
        more = f" | needs a database: {needs}" if needs else ""
        print(f"not judged: {kind} | {many} | {audience} | {why}{more}")
    for kind, road, audience, why in sorted(elsewhere):
        app = built[(kind, road, audience)]
        lacks = elsewhere[(kind, road, audience, why)]
        print(f"asked in {app} only: {kind} | {road} | {audience} | {lacks}: {why}")
    for kind, road, audience in sorted(made_up):
        print(f"made-up choice: {kind} | {road} | {audience} | choices are stored")
    for code, audience in sorted(empty):
        print(f"empty: {code} | {audience} | its parent isn't shown to them")
    shut = {(k, a) for k, r, a, _ in findings if r.startswith("portal ")}
    print(
        f"questions built: {sum(judged.values())} ("
        + ", ".join(f"{a} {n}" for a, n in sorted(judged.items()))
        + f"); portal pairs of kind and audience: {pairs}, with a refusal: {len(shut)}"
    )
    print(
        f"refused: {len(findings)}; not judged: {len(not_judged)} "
        f"({sum(e[2] == _ONE_RIGHT for e in not_judged)} of the second round, "
        f"{sum(e[2] == _OWN_ONLY for e in not_judged)} of the third); "
        f"made-up choices: {len(made_up)}; refused without a period and built "
        f"with one: {len(periods)}; asked in another app only: {len(elsewhere)}; "
        f"empty by declaration: {len(empty)}; "
        f"apps not judged: {broken}; {time.monotonic() - started:.0f} s"
    )
    return 1 if findings or broken or not judged else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
