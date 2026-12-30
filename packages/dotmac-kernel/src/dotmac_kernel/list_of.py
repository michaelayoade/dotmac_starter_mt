"""A list declared once from its data: ``list_of``.

The data object (``dataset_query.query_dataset``) already says what the fields
are, who may see them, how they filter and in what order they come. A list adds
only which of them it shows, what it is sorted by and where a row leads. From
that come the ``ListSpec``, the column catalogue and the reader, so a module
writes none of the three.

A page is asked for by its number; an export or an API reads with cursors
through the data object itself. Every order ends on the key, so no row appears
on two pages or on none while nothing changes.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, installed_datasets
from dotmac_kernel.dataset_query import OrderBy, QueryRefused, all_records
from dotmac_kernel.datasets import (
    MOST_IDS,
    NONE_VALUE,
    RESERVED_PREFIX,
    ColumnType,
    Dataset,
    DatasetQuery,
    Use,
    Viewer,
    asked_rights,
    named_data,
    shown_word,
)
from dotmac_kernel.display import company_zone
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.lists import (
    ActionSpec,
    Figure,
    FilterSpec,
    ListSpec,
    ListSpecError,
    TabSpec,
    VersionSpec,
)
from dotmac_kernel.web_surfaces import STAFF, LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

if TYPE_CHECKING:
    from dotmac_kernel.dataset_export import ExportRoad
    from dotmac_kernel.list_export import ExportResult
    from dotmac_kernel.lists import ListContext

_SEARCH: Final = "search"
_log = logging.getLogger(__name__)


def dataset_for(ctx: ListContext, code: str) -> Dataset:
    """The data a list reads for this request. THE one place a list asks for
    its fields: the page, the count, chosen rows, export and import template
    all come here, and fields that differ per tenant are added here and nowhere
    else. That is the declared data object and the organisation's own fields."""
    from dotmac_kernel.record_own_fields import with_own_fields

    data = named_data(code, installed_datasets())
    if data is not None:
        return with_own_fields(ctx, data)
    raise QueryRefused(f"{code}: no installed module declares this data")


def _key(data: Dataset) -> str:
    if data.key is None:
        raise QueryRefused(f"{data.code}: a list needs a record's key")
    return data.key


@dataclass(frozen=True, slots=True)
class _Declaration:
    """What the list adds to its data. Never the fields themselves."""

    where: str
    columns: tuple[str, ...]
    optional: tuple[str, ...]
    sorts: tuple[str, ...]
    link: str | None
    filters: tuple[str | FilterSpec, ...]
    tabs: tuple[str | TabSpec, ...]
    file_columns: tuple[str, ...]


class _RecordChoices:
    """What a person picks a reference from: the records of the data ``code``
    that they may see, named by its title, and the choice of the records that
    reach none. The first MOST_IDS in the data's order are offered; any other is
    found by words or looked up by its id (``lists.SearchedOptions``)."""

    def __init__(self, code: str, none: str, home: str = "") -> None:
        self.code = code
        self.none = none
        #: The module of the record whose box this is; ``""``: not known.
        self.home = home

    def __call__(self, ctx: ListContext) -> tuple[tuple[str, str], ...]:
        offered, _more = self._ask(ctx)
        return (*offered, (NONE_VALUE, self.none))

    def more(self, ctx: ListContext) -> bool:
        return self._ask(ctx)[1]

    def find(self, ctx: ListContext, words: str) -> tuple[tuple[str, str], ...]:
        return self._ask(ctx, titled=words)[0]

    def named(
        self, ctx: ListContext, values: Sequence[str]
    ) -> tuple[tuple[str, str], ...]:
        ids = tuple(value for value in values if value != NONE_VALUE)
        found: tuple[tuple[str, str], ...] = ()
        if ids and len(ids) <= MOST_IDS:
            try:
                found = self._ask(ctx, ids=ids)[0]
            except QueryRefused:  # not an id at all: no record has that value
                found = ()
        if NONE_VALUE in values:
            found = (*found, (NONE_VALUE, self.none))
        return found

    def _ask(
        self,
        ctx: ListContext,
        *,
        titled: str = "",
        ids: tuple[str, ...] = (),
        offered: bool = False,
        kept: tuple[str, ...] = (),
        filters: Mapping[str, str] | None = None,
    ) -> tuple[tuple[tuple[str, str], ...], bool]:
        """``offered``: only what may be newly chosen, and ``kept``.
        ``filters`` narrow them (``link(only=)``)."""
        data = dataset_for(ctx, self.code)
        if not _may_choose(ctx, data):
            return (), False
        key = _key(data)
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        # An outsider's record is named by the title fields given to them; with
        # none given every one is asked, and refused.
        reader: Any = data.reader
        given = getattr(reader, "named_for", None)
        named = (given(viewer) if given else ()) or data.named_by
        asked = DatasetQuery(
            viewer,
            tuple(dict.fromkeys((key, *named))),
            dict(filters or {}),
            None,
            MOST_IDS,
            ids=ids,
            road=Use.LIST,
            titled=titled,
            offered=offered,
            kept=kept,
            chooses_for=self.home,
        )
        page = reader.page(ctx.db, TenantScope(ctx.tenant_id), asked)
        found = tuple((str(row[key]), data.name_of(row)) for row in page.rows)
        return found, page.next is not None


def _is_off(code: str) -> bool:
    try:
        installed = installed_datasets()
    except ContributionError:
        return False  # nothing is composed: nothing is off
    return named_data(code, installed) is None


def _record_rights(data: Dataset) -> tuple[str, ...]:
    """The rights to name the records of ``data``: the data's and its titles'."""
    named = (c.permission for c in data.columns if c.name in data.named_by)
    return tuple(right for right in (data.permission, *named) if right)


def _may_choose(ctx: ListContext, data: Dataset) -> bool:
    if ctx.audience != STAFF:
        # asked under the audience's own right; the reader narrows to their rows
        reader: Any = data.reader
        return reader.may_read(
            Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        )
    return all(ctx.can(right) for right in _record_rights(data))


def _may_see_card(
    ctx: ListContext, data: Dataset, viewer: Viewer, card: Figure
) -> bool:
    """Whether the person may see the card's field and use its filters."""
    columns = {column.name: column for column in data.columns}
    summed = (card.total, data.currencies.get(card.total)) if card.total else ()
    for name in filter(None, summed):
        right = columns[name].permission
        if right and not viewer.holds(right):
            return False
    records = {f.name: f.record for f in data.filters if f.record}
    for key in card.filters:
        if not all(viewer.holds(r) for r in data.filter_rights(key)):
            return False
        if key in records and not _may_choose(ctx, dataset_for(ctx, records[key])):
            return False
    return True


def _unsortable(data: Dataset, name: str) -> bool:
    """A private field nobody may ask by, or one matched whole only."""
    return data.closed_field(name) or any(
        c.name == name and c.whole for c in data.columns
    )


def _people_made(names: Sequence[str]) -> list[str]:
    return [name for name in names if name.startswith(RESERVED_PREFIX)]


def _shown(said: _Declaration, data: Dataset) -> tuple[str, ...]:
    """The declared columns, then any field people have made."""
    return (*said.columns, *_people_made([c.name for c in data.columns]))


def _column_specs(said: _Declaration, data: Dataset) -> tuple[ColumnSpec, ...]:
    fields = {column.name: column for column in data.columns}
    catalogued = []
    for position, name in enumerate(_shown(said, data)):
        how: dict[str, Any] = {
            "default": name in said.columns and name not in said.optional,
            "sortable": name in said.sorts and not _unsortable(data, name),
        }
        if position == 0:
            how["required"] = True
            if said.link:
                how["kind"] = "record_link"
        catalogued.append(ColumnSpec.of(fields[name], **how))
    return tuple(catalogued)


def _filter_specs(said: _Declaration, data: Dataset) -> tuple[FilterSpec, ...]:
    fields = {column.name: column for column in data.columns}
    search = _search_of(data)
    declared = {f.name: f for f in data.filters}
    offers: list[FilterSpec] = []
    people = _people_made(list(declared))
    for item in (*said.filters, *people):
        key = item if isinstance(item, str) else item.key
        if key not in declared or key == search:
            raise ListSpecError(f"{said.where}: {key!r} is not a filter of the data")
        if data.closed_filter(key):
            if key in people:
                continue
            raise ListSpecError(
                f"{said.where}: filter {key!r} reads a private field; a list "
                "does not filter on one"
            )
        rights = data.filter_rights(key)
        if declared[key].id_set:
            record = declared[key].record
            if record is None:
                raise ListSpecError(
                    f"{said.where}: relation filter {key!r} names no record= to "
                    "take its choices from"
                )
            if not isinstance(item, FilterSpec) or item.options is not None:
                raise ListSpecError(
                    f"{said.where}: relation filter {key!r} takes a FilterSpec "
                    "with its words and no options: record= supplies them"
                )
            if item.permission is not None and item.permission not in rights:
                raise ListSpecError(
                    f"{said.where}: filter {key!r} states another right"
                )
            home = data.code.partition(".")[0]
            offers.append(_relation_spec(item, record, rights, home))
            continue
        if len(rights) > 1:
            raise ListSpecError(
                f"{said.where}: filter {key!r} needs more than one right"
            )
        right = rights[0] if rights else None
        if isinstance(item, FilterSpec):
            if item.permission != right:
                raise ListSpecError(
                    f"{said.where}: filter {key!r} states another right"
                )
            offers.append(item)
            continue
        # a filter named otherwise than its field, which the page's own words need
        reads = declared[key].reads
        source = fields.get(key) or (fields.get(reads[0]) if len(reads) == 1 else None)
        if source is None or not source.label_id:
            raise ListSpecError(f"{said.where}: filter {key!r} needs a FilterSpec")
        words = source.choices
        if source.type == ColumnType.BOOLEAN and not words:
            raise ListSpecError(
                f"{said.where}: filter {key!r} needs words for yes and no"
            )
        dated = source.type in (ColumnType.DATE, ColumnType.DATETIME)
        offers.append(
            FilterSpec(
                key,
                LocalizedText(source.label_id, source.label),
                options=words or None,
                kind="date" if dated else "text",
                permission=right,
            )
        )
    return tuple(offers)


def _relation_spec(
    item: FilterSpec, record: str, rights: tuple[str, ...], home: str
) -> FilterSpec:
    """The list's control for a relation filter: the records of ``record`` to
    pick from and, always, the choice of the records that reach none of them,
    which are never left out without a word."""
    none = LocalizedText(f"lists.none.{item.key}", "None")
    options = _RecordChoices(record, none.default, home)
    return replace(item, options=options, permission=rights[0], many=True)


def _tab_specs(said: _Declaration, data: Dataset) -> tuple[TabSpec, ...]:
    """The declared tabs; a field named instead gives one tab for each of its
    choices, shown while it has rows. "All" comes first unless one is declared."""
    if not said.tabs:
        return ()
    fields = {column.name: column for column in data.columns}
    tabs: list[TabSpec] = []
    for item in said.tabs:
        if isinstance(item, TabSpec):
            tabs.append(item)
            continue
        source = fields.get(item)
        if source is None or not source.choices:
            raise ListSpecError(
                f"{said.where}: tabs follow from {item!r}, which has no choices"
            )
        for value, word in source.choices:
            code = re.sub(r"[^a-z0-9_]", "_", value.lower())
            tabs.append(TabSpec(f"{item}_{code}", word, {item: value}, always=False))
    for tab in tabs:
        if private := [name for name in tab.filters if data.private_filter(name)]:
            raise ListSpecError(
                f"{said.where}: tab {tab.code!r} filters on private {private}"
            )
    if all(tab.filters for tab in tabs):
        every = LocalizedText(f"{data.code}.tab.all", "All")
        tabs.insert(0, TabSpec("all", every))
    return tuple(tabs)


def _check_cards(
    where: str, data: Dataset, cards: Sequence[Figure], offered: set[str]
) -> None:
    columns = {column.name: column for column in data.columns}
    counted = getattr(data.reader, "related_counts", ())
    numbers = (ColumnType.INTEGER, ColumnType.DECIMAL, ColumnType.MONEY)
    for card in cards:
        what = f"{where}: card {card.label.message_id!r}"
        if card.data not in ("", data.code):
            raise ListSpecError(f"{what} reads other data than the list")
        for key, value in card.filters.items():
            if key not in offered:
                raise ListSpecError(f"{what}: {key!r} is not a filter of the list")
            if why := data.filter_refusal(key, value):
                raise ListSpecError(f"{what}: {why}")
        if not card.total:
            continue
        column = columns.get(card.total)
        if column is None or card.total in counted or column.type not in numbers:
            raise ListSpecError(f"{what}: {card.total!r} is not a number of the data")
        currency = data.currencies.get(card.total)
        if column.type is ColumnType.MONEY and currency is None:
            raise ListSpecError(f"{what}: {card.total!r} names no currency")
        for name in filter(None, (card.total, currency)):
            if data.closed_field(name):
                raise ListSpecError(f"{what}: {name!r} is private with no own right")
            if not data.allows(name, Use.LIST):
                raise ListSpecError(f"{what}: {name!r} is not marked for a list")


def _search_of(data: Dataset) -> str | None:
    return next((f.name for f in data.filters if f.free_text), None)


class _DatasetList:
    """The ``ListReader`` of a declared list. It keeps the data object's code
    and the list's own additions, never its fields."""

    def __init__(
        self,
        data: Dataset,
        said: _Declaration,
        unindexed_rows: int | None,
        picks: Sequence[str] = (),
        asks_rights: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self.asks_rights = asks_rights
        self.code = data.code
        self.said = said
        self.unindexed_rows = unindexed_rows
        #: The data a filter or a form picks records from.
        self.record_codes = frozenset(picks) | frozenset(
            f.record for f in data.filters if f.record
        )
        self._data = data

    @property
    def permissions(self) -> frozenset[str]:
        """Every right the data may ask about, the same ones its files ask, and
        those to name the records a form picks from."""
        more = self.asks_rights() if self.asks_rights else ()
        return (asked_rights(self._data) | frozenset(more)) | {
            right
            for data in installed_datasets()
            if data.code in self.record_codes
            for right in (*_record_rights(data), data.sees_all)
            if right
        }

    def figure(
        self, ctx: ListContext, query: Any, card: Figure
    ) -> list[tuple[str, Any]] | None:
        """The number of a card over what the list shows for ``query``; ``None``
        for a person who may not see its field or use its filters."""
        data, reader, viewer, scope = self._read(ctx)
        if not _may_see_card(ctx, data, viewer, card):
            return None
        asked = self._asked(ctx, data, viewer, query, 1)
        return reader.figure(ctx.db, scope, asked, card.filters, card.total)

    def card_counts(
        self, ctx: ListContext, query: Any, cards: Sequence[Figure]
    ) -> list[int | None]:
        """The numbers of the cards that count, read as the tab counts are (one
        statement; a relation filter by its own); ``None`` as in ``figure``."""
        data, reader, viewer, scope = self._read(ctx)
        seen = [_may_see_card(ctx, data, viewer, card) for card in cards]
        asked = self._asked(ctx, data, viewer, query, 1)
        shown = list(zip(cards, seen, strict=True))
        wanted = [card.filters for card, may in shown if may and not card.unseen]
        counts = iter(reader.tab_counts(ctx.db, scope, asked, wanted))

        def number(card: Figure) -> int:
            if not card.unseen:
                return next(counts)
            narrowed = replace(asked, filters={**asked.filters, **card.filters})
            return reader.unseen(ctx.db, scope, narrowed)

        return [number(card) if may else None for card, may in shown]

    def series(
        self,
        ctx: ListContext,
        query: Any,
        date_field: str,
        per: str,
        total: str,
        start: date,
        end: date,
    ) -> list[tuple[date, str, Any]]:
        """The list's records per period between two days, both included."""
        data, reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, query, 1)
        column = {c.name: c for c in data.columns}.get(total)
        return reader.series(
            ctx.db,
            scope,
            replace(asked, zone=company_zone(ctx.db, ctx.tenant_id)),
            date_field,
            per,
            total,
            (data.currencies.get(total, "") if column else ""),
            start=start,
            end=end,
        )

    def searchable(self, ctx: ListContext) -> bool:
        """Whether this person has a search box: a search with a field left."""
        data, reader, viewer, _scope = self._read(ctx)
        name = _search_of(data)
        return bool(name) and reader.searchable(viewer, name)

    def declared(
        self, ctx: ListContext
    ) -> tuple[tuple[ColumnSpec, ...], tuple[FilterSpec, ...], tuple[TabSpec, ...]]:
        """The columns, filter controls and tabs for this request."""
        data = dataset_for(ctx, self.code)
        offered = _filter_specs(self.said, data)
        # A filter that needs several rights exists only for who holds them all,
        # and so does a tab that sets it.
        barred = {
            f.key
            for f in offered
            if not all(ctx.can(right) for right in data.filter_rights(f.key))
        }
        # Nor for who may not name the records it is picked from.
        records = {f.name: f.record for f in data.filters if f.record}
        barred |= {
            f.key
            for f in offered
            if f.key in records
            and not _may_choose(ctx, dataset_for(ctx, records[f.key]))
        }
        return (
            _column_specs(self.said, data),
            tuple(f for f in offered if f.key not in barred),
            tuple(
                tab
                for tab in _tab_specs(self.said, data)
                if not barred & set(tab.filters)
            ),
        )

    def tab_counts(
        self, ctx: ListContext, query: Any, tabs: Sequence[Mapping[str, str]]
    ) -> list[int]:
        """One statement for every tab, over the rows this person reads."""
        data, reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, query, 1)
        return reader.tab_counts(ctx.db, scope, asked, tabs)

    def export(
        self,
        ctx: ListContext,
        query: Any,
        *,
        file_type: str,
        person_id: UUID,
        columns: Sequence[str] | None,
        picked: Sequence[str],
        ids: Sequence[str],
        road: ExportRoad,
    ) -> ExportResult:
        """The file of the list as asked: its tab, filters and search, or the
        chosen records among them. ``columns`` are a saved choice; without one
        the file's declared columns. A column the person may not see is left
        out, and so is a private one they did not pick themselves
        (``picked``)."""
        data, _reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, query, 1)
        if ids and not all_records(data, ctx.db, scope, viewer, ids, asked.filters):
            raise ExportRefused("a chosen record is not in this list")
        held = set(asked.columns)
        wanted = columns or self.said.file_columns
        private = {column.name for column in data.columns if column.private}
        fields = tuple(
            name
            for name in wanted
            if name in held
            and data.allows(name, Use.FILE)
            and (name not in private or name in picked)
        )
        if not fields:
            raise ExportRefused("this file would hold no column")
        return road(
            ctx,
            data,
            file_type=file_type,
            person_id=person_id,
            fields=fields,
            filters=dict(asked.filters),
            ids=tuple(ids),
        )

    def _read(self, ctx: ListContext) -> tuple[Dataset, Any, Viewer, TenantScope]:
        data = dataset_for(ctx, self.code)
        if not ctx.can(data.permission):
            raise QueryRefused(f"{self.code}: this needs a permission")
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        return data, data.reader, viewer, TenantScope(ctx.tenant_id)

    def _asked(
        self,
        ctx: ListContext,
        data: Dataset,
        viewer: Viewer,
        query: Any,
        limit: int,
        ids: Sequence[str] = (),
    ) -> DatasetQuery:
        """`_query`, with the company's zone where a filter counts its days."""
        asked = self._query(data, viewer, query, limit, ids=ids)
        moments = {c.name for c in data.columns if c.type == ColumnType.DATETIME}
        if not moments & set(asked.filters):
            return asked
        return replace(asked, zone=company_zone(ctx.db, ctx.tenant_id))

    def _query(
        self,
        data: Dataset,
        viewer: Viewer,
        query: Any,
        limit: int,
        ids: Sequence[str] = (),
    ) -> DatasetQuery:
        by_name = {column.name: column for column in data.columns}
        # A column the person may not see is not asked for; the rest still are.
        columns = tuple(
            name
            for name in dict.fromkeys((_key(data), *_shown(self.said, data)))
            if ((right := by_name[name].permission) is None or viewer.holds(right))
            and (name == _key(data) or data.allows(name, Use.LIST))
        )
        filters = dict(getattr(query, "filters", ()) or ())
        if private := [name for name in filters if data.closed_filter(name)]:
            raise QueryRefused(f"{self.code}: a list does not filter on {private}")
        words = getattr(query, _SEARCH, None)
        search = _search_of(data)
        if words and search:
            if data.closed_filter(search):
                raise QueryRefused(f"{self.code}: the search reads a private field")
            filters[search] = words
        return DatasetQuery(
            viewer, columns, filters, None, limit, ids=tuple(ids), road=Use.LIST
        )

    def _order(self, data: Dataset, query: Any) -> tuple[OrderBy, ...]:
        name = getattr(query, "sort_by", None) or data.order[0]
        if _unsortable(data, name):
            raise QueryRefused(f"{self.code}: a list is not ordered by {name!r}")
        return (OrderBy(name, getattr(query, "sort_dir", "asc") == "desc"),)

    def _row(self, data: Dataset, found: Mapping[str, Any]) -> dict[str, Any]:
        ident = str(found[_key(data)])
        row: dict[str, Any] = {"id": ident}
        columns = {column.name: column for column in data.columns}
        for name in _shown(self.said, data):
            if name not in found:
                continue
            column = columns[name]
            value = found[name]
            if column.record and _is_off(column.record):
                value = None  # its module is off; the kept name stands beside it
            if column.type in (ColumnType.CHOICE, ColumnType.BOOLEAN):
                value = shown_word(column, value)
            row[name] = value
        if self.said.link:
            row["href"] = self.said.link.format(id=quote(ident, safe=""))
        return row

    def count(self, ctx: ListContext, query: Any) -> int:
        data, reader, viewer, scope = self._read(ctx)
        total = reader.count(ctx.db, scope, self._asked(ctx, data, viewer, query, 1))
        if self.unindexed_rows is not None and total > self.unindexed_rows:
            _log.warning(
                "list %s: %s records, past the %s it is declared fast up to "
                "without its indexes",
                self.code,
                total,
                self.unindexed_rows,
            )
        return total

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        data, reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, query, query.per_page)
        found = reader.screen(
            ctx.db, scope, asked, order=self._order(data, query), offset=query.offset
        )
        return [self._row(data, row) for row in found]

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> list[dict[str, Any]]:
        data, reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, query, limit)
        found = reader.screen(
            ctx.db, scope, asked, order=self._order(data, query), offset=0
        )
        return [self._row(data, row) for row in found]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> list[str]:
        data, reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, query, limit)
        found = reader.screen(
            ctx.db, scope, asked, order=(OrderBy(_key(data)),), offset=0
        )
        return [str(row[_key(data)]) for row in found]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        data, reader, viewer, scope = self._read(ctx)
        asked = self._asked(ctx, data, viewer, None, len(ids), ids=ids)
        found = reader.screen(
            ctx.db, scope, asked, order=(OrderBy(_key(data)),), offset=0
        )
        return {row["id"]: row for row in (self._row(data, item) for item in found)}


@dataclass(frozen=True, slots=True)
class DeclaredList:
    """What a manifest takes: ``lists=(declared.spec,)`` and
    ``column_catalogues=(declared.catalogue,)``, with the data object itself in
    ``datasets``."""

    spec: ListSpec
    catalogue: ColumnCatalogueSpec


def _check_roads(
    where: str,
    data: Dataset,
    offered: Sequence[str],
    optional: Sequence[str],
    sorts: Iterable[str],
    file_columns: Sequence[str],
) -> None:
    """A list of marked data names only fields marked for what it does with them:
    shown (LIST), offered to add (LIST or PICK), ordered by (SORT, or the data's
    own order), in the file (FILE). Filters and search were checked with the data."""
    uses = {column.name: column.uses for column in data.columns}
    marks = (
        (
            "shown",
            [
                n
                for n in offered
                if n not in optional and not (uses[n] or Use(0)) & Use.LIST
            ],
        ),
        ("offered", [n for n in optional if not data.allows(n, Use.LIST)]),
        (
            "ordered by",
            [n for n in sorts if n not in data.order and not data.allows(n, Use.SORT)],
        ),
        ("in the file", [n for n in file_columns if not data.allows(n, Use.FILE)]),
    )
    for what, names in marks:
        if data.marked and names:
            raise ListSpecError(f"{where}: {names} are not marked to be {what}")


def list_of(
    data: Dataset,
    *,
    title: LocalizedText,
    route: str,
    columns: Sequence[str],
    optional: Sequence[str] = (),
    sortable: Sequence[str] = (),
    sort: str | None = None,
    direction: str = "asc",
    link: str | None = None,
    filters: Sequence[str | FilterSpec] = (),
    tabs: Sequence[str | TabSpec] = (),
    tabs_shown: int = 6,
    file_columns: Sequence[str] = (),
    actions: Sequence[ActionSpec] = (),
    version: VersionSpec | None = None,
    export_permission: str | None = None,
    page_size: int = 25,
    page_sizes: Sequence[int] | None = None,
    unindexed_rows: int | None = None,
    cards: Sequence[Figure] = (),
    views: Sequence[str] = ("list",),
    picks: Sequence[str] = (),
    asks_rights: Callable[[], Iterable[str]] | None = None,
) -> DeclaredList:
    """The list of ``data``, under the same code.

    ``columns`` are the fields it offers, first the one that names a row;
    ``optional`` those not shown until a person picks them. ``sort`` is the
    first order (default: the data object's) and is added to ``sortable``.
    ``link`` is a row's address with ``{id}`` where the key goes. ``filters``
    names data filters that have words of their own (a field of that name), or
    gives a ``FilterSpec`` for the others. The data object's search, if it has
    one, is the list's search box.

    A column sorted or filtered on needs an index that begins with it (after the
    organisation). Without one, ``unindexed_rows`` says up to how many records
    the list is fast without it; past that each page is logged as slow. The
    search box is not counted: no ordinary index serves "anywhere in the text".

    ``cards`` are ``figure`` declarations shown above the list, over its open
    tab, search and filters. ``views`` is reserved: only the list is built.
    """
    where = f"list of {data.code!r}"
    if not hasattr(data.reader, "screen"):
        raise ListSpecError(f"{where} needs data declared with query_dataset")
    if views != ("list",) and views != ["list"]:
        raise ListSpecError(f"{where}: only the list view is built, not {views!r}")
    fields = {column.name: column for column in data.columns}
    offered = tuple(columns)
    wanted = sort or data.order[0]
    sorts = dict.fromkeys((wanted, *sortable))
    if not offered or len(set(offered)) != len(offered):
        raise ListSpecError(f"{where} names each column once, and at least one")
    for names, what in ((offered, "column"), (optional, "optional"), (sorts, "sort")):
        stray = [name for name in names if name not in (offered or fields)]
        if stray:
            raise ListSpecError(f"{where}: {what} {stray} is not among its columns")
    missing = [name for name in offered if name not in fields]
    if missing:
        raise ListSpecError(f"{where}: {missing} are not fields of the data")
    if offered[0] in optional:
        raise ListSpecError(f"{where}: the first column names a row and is shown")

    if stray := [name for name in file_columns if name not in offered]:
        raise ListSpecError(f"{where}: file column {stray} is not among its columns")
    # A field the tabs follow is a filter too: a tab sets it in the address.
    named = {item if isinstance(item, str) else item.key for item in filters}
    followed = [t for t in tabs if isinstance(t, str) and t not in named]
    search = _search_of(data)
    if search and data.closed_filter(search):
        raise ListSpecError(
            f"{where}: the search {search!r} reads a private field; a list does "
            "not search one"
        )
    # The file follows the data's whole order and everyone gets the first sort,
    # so no part of those is private.
    private = [
        n for n in dict.fromkeys((wanted, *data.order)) if data.private_field(n)
    ] + [n for n in sorts if _unsortable(data, n)]
    if private:
        raise ListSpecError(
            f"{where}: {list(dict.fromkeys(private))} are private; a list is not "
            "ordered by them (never by the data's order or first sort; else only "
            "with a right of its own, and not a field matched whole)"
        )
    counted = getattr(data.reader, "related_counts", ())
    if refused := [name for name in sorts if name in counted]:
        raise ListSpecError(f"{where}: {refused} count related records: not sorted")
    _check_roads(where, data, offered, tuple(optional), sorts, file_columns)
    said = _Declaration(
        where,
        offered,
        tuple(optional),
        tuple(sorts),
        link,
        (*filters, *followed),
        tuple(tabs),
        tuple(file_columns)
        or tuple(n for n in offered if n not in optional and data.allows(n, Use.FILE)),
    )
    catalogued = _column_specs(said, data)
    offers = _filter_specs(said, data)

    keys = [item if isinstance(item, str) else item.key for item in said.filters]
    reader: Any = data.reader  # it has ``screen``: query_dataset's
    missing_index = reader.unindexed(said.sorts, keys)
    if missing_index and unindexed_rows is None:
        raise ListSpecError(
            f"{where}: no index serves sorting or filtering on {missing_index}; "
            "declare one on (organisation, field), or say unindexed_rows=N, the "
            "number of records up to which this list stays fast"
        )

    _check_cards(where, data, cards, {f.key for f in offers})
    sizes = tuple(page_sizes or sorted({25, 50, 100, page_size}))
    spec = ListSpec(
        code=data.code,
        title=title,
        route=route,
        read=data.permission,
        columns=data.code,
        reader=_DatasetList(
            data,
            said,
            unindexed_rows if missing_index else None,
            picks,
            asks_rights,
        ),
        filters=offers,
        tabs=_tab_specs(said, data),
        tabs_shown=tabs_shown,
        actions=tuple(actions),
        version=version,
        # no button where a file of the list would hold no column: which lists
        # have one is their owner's, by marking fields for it
        export_permission=export_permission if said.file_columns else None,
        cards=tuple(cards),
    )
    catalogue = ColumnCatalogueSpec(
        data.code,
        catalogued,
        default_sort=wanted,
        default_direction=direction,
        page_size=page_size,
        page_sizes=sizes,
        dataset=data.code,
    )
    return DeclaredList(spec, catalogue)


__all__ = ["DeclaredList", "dataset_for", "list_of"]
