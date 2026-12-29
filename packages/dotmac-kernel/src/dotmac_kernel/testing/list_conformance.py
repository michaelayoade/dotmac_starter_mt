"""Test kit every declared list passes: rights, organisation, columns, private
fields, filter equals export, tab counts and limits.

The module gives a few sample records in two organisations and a way to open a
list context for a person with some rights; the kit does the rest against the
real database, through the list's own reader and the export road::

    assert_declared_list(PLANS, PLAN_DATA, context=context, sample=ListSample(...))

The sample must be real enough to tell: every filter has at least one value that
finds something, and every tab filter is among the declared filters. A check
that could pass over an empty set asserts the set first.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from dotmac_kernel import list_export
from dotmac_kernel.dataset_export import ExportRoad, kernel_export_road
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.datasets import Dataset
from dotmac_kernel.list_of import DeclaredList, _unsortable
from dotmac_kernel.lists import ListContext

#: Opens a list context of one organisation for a person holding these rights.
ContextFor = Callable[[UUID, frozenset[str]], AbstractContextManager[ListContext]]


@dataclass(frozen=True, slots=True)
class ListSample:
    organisation: UUID
    #: Ids of every record of ``organisation`` the list shows.
    ids: frozenset[str]
    other_organisation: UUID
    #: Ids of records of ``other_organisation``.
    strangers: frozenset[str]
    #: Filter name to the values to try; every declared filter is named.
    values: Mapping[str, Sequence[str]] = field(default_factory=dict)
    #: Words that find some of the records; empty when the data has no search.
    words: str = ""


def _query(**asked: Any) -> Any:
    said: dict[str, Any] = {
        "filters": {},
        "search": None,
        "sort_by": None,
        "sort_dir": "asc",
        "per_page": 100,
        "offset": 0,
    }
    said.update(asked)
    return SimpleNamespace(**said)


def _refused(run: Callable[[], object], what: str) -> None:
    try:
        run()
    except (QueryRefused, list_export.ExportRefused, list_export.ExportForbidden):
        return
    raise AssertionError(f"not refused: {what}")


@contextmanager
def _export_limit(rows: int) -> Iterator[None]:
    held = list_export._limit_source
    list_export._limit_source = lambda db, organisation: rows
    try:
        yield
    finally:
        list_export._limit_source = held


class _Kit:
    def __init__(
        self,
        declared: DeclaredList,
        data: Dataset,
        context: ContextFor,
        sample: ListSample,
        road: ExportRoad,
    ) -> None:
        self.spec = declared.spec
        self.catalogue = declared.catalogue
        #: The declared list's own reader, which has more than a ``ListReader``.
        reader: Any = declared.spec.reader
        self.reader = reader
        self.data = data
        self.context = context
        self.sample = sample
        self.road = road
        self.rights = frozenset(self.reader.permissions) | frozenset(
            r for r in (self.spec.export_permission, data.export_permission) if r
        )
        self.first = self.catalogue.columns[0].key
        self.said = self.reader.said

    def open(self, rights: Collection[str] | None = None, organisation: Any = None):
        return self.context(
            organisation or self.sample.organisation,
            self.rights if rights is None else frozenset(rights),
        )

    def rows(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self.reader.rows(ctx, query, limit=len(self.sample.ids) + 1)

    def file(
        self,
        ctx: ListContext,
        query: Any,
        ids: Sequence[str] = (),
        road: ExportRoad | None = None,
    ) -> list[list[str]]:
        result = self.reader.export(
            ctx,
            query,
            file_type="csv",
            person_id=UUID(ctx.actor_id),
            columns=None,
            picked=(),
            ids=tuple(ids),
            road=road or self.road,
        )
        return list(csv.reader(io.StringIO(result.body.decode("utf-8-sig"))))

    def questions(self) -> list[tuple[str, Any]]:
        """Nothing asked, each filter value, each tab, the search, and the
        search with each."""
        named = [f.key for f in self.spec.filters]
        unsampled = [name for name in named if not self.sample.values.get(name)]
        assert not unsampled, f"filters with no sample value: {unsampled}"
        asked: list[tuple[str, dict[str, str]]] = [("everything", {})]
        asked += [
            (f"{name}={value}", {name: value})
            for name in named
            for value in self.sample.values[name]
        ]
        asked += [(f"tab {t.code}", dict(t.filters)) for t in self.spec.tabs]
        out = [(what, _query(filters=filters)) for what, filters in asked]
        if self.sample.words:
            out += [
                (f"{what} + search", _query(filters=f, search=self.sample.words))
                for what, f in asked
            ]
        return out

    # -- the checks ----------------------------------------------------------
    def organisation(self) -> None:
        sample = self.sample
        assert sample.ids and sample.strangers, "the sample needs both organisations"
        assert not sample.ids & sample.strangers
        with self.open() as ctx:
            found = self.reader.ids(ctx, _query(), limit=len(sample.ids) + 1)
            assert sorted(found) == sorted(sample.ids), "not the organisation's records"
            assert self.reader.records(ctx, sorted(sample.strangers)) == {}
            _refused(
                lambda: self.file(ctx, _query(), ids=sorted(sample.strangers)[:1]),
                "a stranger's record chosen for a file",
            )
        with self.open(organisation=sample.other_organisation) as ctx:
            found = self.reader.ids(ctx, _query(), limit=len(sample.ids) + 1)
            assert not set(found) & sample.ids, "records of another organisation"

    def columns(self) -> None:
        offered = {column.key for column in self.catalogue.columns}
        for column in self.catalogue.columns:
            # as list_of: a private field with a right of its own may be asked
            # by its holders, unless it is matched whole only
            if _unsortable(self.data, column.key):
                assert not column.sortable, f"private column sorted: {column.key}"
        for spec in self.spec.filters:
            assert not self.data.closed_filter(spec.key), f"private filter: {spec.key}"
        with self.open() as ctx:
            rows = self.rows(ctx, _query())
            assert rows, "no rows"
            for row in rows:
                stray = set(row) - offered - {"id", "href"}
                assert not stray, f"columns the list does not declare: {stray}"
                assert offered <= set(row), f"missing: {offered - set(row)}"
            head = self.file(ctx, _query())[0]
            assert len(head) <= len(offered)

    def rights_(self) -> None:
        data = self.data
        with self.open(self.rights - {data.permission}) as ctx:
            for name, run in (
                ("count", lambda: self.reader.count(ctx, _query())),
                ("page", lambda: self.reader.page(ctx, _query())),
                ("ids", lambda: self.reader.ids(ctx, _query(), limit=10)),
                ("tabs", lambda: self.reader.tab_counts(ctx, _query(), [{}])),
                ("file", lambda: self.file(ctx, _query())),
            ):
                _refused(run, f"{name} without the data's right")
        if self.spec.export_permission:
            with self.open(self.rights - {self.spec.export_permission}) as ctx:
                _refused(lambda: self.file(ctx, _query()), "file without export right")
        fields = {column.name: column for column in data.columns}
        for column in self.catalogue.columns:
            right = fields[column.key].permission
            if right is None:
                continue
            with self.open(self.rights - {right}) as ctx:
                for row in self.rows(ctx, _query()):
                    assert column.key not in row, f"{column.key} without its right"
                head = self.file(ctx, _query())[0]
                assert column.label.default not in head, f"{column.key} in the file"
                if column.sortable:
                    _refused(
                        lambda key=column.key: self.reader.page(
                            ctx, _query(sort_by=key)
                        ),
                        f"sort by {column.key} without its right",
                    )
        for spec in self.spec.filters:
            value = self.sample.values[spec.key][0]
            query = _query(filters={spec.key: value})
            for right in data.filter_rights(spec.key):
                with self.open(self.rights - {right}) as ctx:
                    _refused(
                        lambda asked=query: self.reader.count(ctx, asked),
                        f"filter {spec.key} without {right}",
                    )

    def filter_equals_export(self) -> None:
        assert self.first in self.said.file_columns, (
            "the file holds the column that names a row"
        )
        narrowed = False
        with self.open() as ctx:
            everything = len(self.sample.ids)
            for what, query in self.questions():
                listed = self.rows(ctx, query)
                ids = [row["id"] for row in listed]
                assert len(ids) == len(set(ids)), f"{what}: a row twice"
                assert set(ids) <= self.sample.ids, f"{what}: a stranger"
                assert self.reader.count(ctx, query) == len(ids), f"{what}: count"
                paged: list[str] = []
                for offset in range(0, len(ids) + 1, 2):
                    page = _query(**{**vars(query), "per_page": 2, "offset": offset})
                    rows = self.reader.page(ctx, page)
                    assert len(rows) <= 2, f"{what}: a page longer than asked"
                    paged += [row["id"] for row in rows]
                assert paged == ids, f"{what}: the pages are not the list"
                narrowed = narrowed or 0 < len(ids) < everything
                table = self.file(ctx, query)
                column = next(
                    c for c in self.catalogue.columns if c.key == self.first
                ).label.default
                place = table[0].index(column)
                assert sorted(line[place] for line in table[1:]) == sorted(
                    str(row[self.first]) for row in listed
                ), f"{what}: the file is not the list"
            chosen = sorted(self.sample.ids)[:2]
            assert len(self.file(ctx, _query(), ids=chosen)) == len(chosen) + 1
        if self.spec.filters or self.sample.words:
            assert narrowed, "no sample value narrows the list: nothing was proven"

    def tab_counts(self) -> None:
        tabs = [dict(tab.filters) for tab in self.spec.tabs]
        if not tabs:
            return
        keys = {name for tab in tabs for name in tab}
        with self.open() as ctx:
            for what, query in self.questions():
                if keys & set(query.filters):
                    continue
                together = self.reader.tab_counts(ctx, query, tabs)
                for tab, total in zip(tabs, together, strict=True):
                    one = _query(filters={**query.filters, **tab}, search=query.search)
                    assert total == self.reader.count(ctx, one), f"{what}: tab {tab}"

    def limits(self) -> None:
        with self.open() as ctx:
            total = len(self.sample.ids)
            assert total > 1, "the sample needs two records to show a limit"
            assert len(self.reader.ids(ctx, _query(), limit=1)) == 1
            with _export_limit(total):
                assert len(self.file(ctx, _query())) == total + 1
            with _export_limit(total - 1):
                _refused(lambda: self.file(ctx, _query()), "a file over the limit")


def sample_of(
    declared: DeclaredList,
    *,
    context: ContextFor,
    rights: Collection[str],
    organisation: UUID,
    ids: Collection[str],
    other_organisation: UUID,
    strangers: Collection[str],
) -> ListSample:
    """A `ListSample` read off records already made: each filter's values are
    what the rows hold, else its first choices. A filter for which nothing is
    found stays without a value, and the kit refuses the sample."""
    spec = declared.spec
    reader: Any = spec.reader
    values: dict[str, list[str]] = {}
    with context(organisation, frozenset(rights)) as ctx:
        rows = reader.rows(ctx, _query(), limit=len(ids) + 1)
        for one in spec.filters:
            found = [str(row[one.key]) for row in rows if row.get(one.key)]
            if not found:
                options = one.options or ()
                if callable(options):
                    options = options(ctx)
                found = [str(value) for value, _ in options]
            values[one.key] = list(dict.fromkeys(found))[:2]
    return ListSample(
        organisation,
        frozenset(ids),
        other_organisation,
        frozenset(strangers),
        values,
    )


def assert_declared_list(
    declared: DeclaredList,
    data: Dataset,
    *,
    context: ContextFor,
    sample: ListSample,
    road: ExportRoad = kernel_export_road,
) -> None:
    """Every check of a declared list; ``road`` is the app's own export road."""
    kit = _Kit(declared, data, context, sample, road)
    kit.organisation()
    kit.columns()
    kit.filter_equals_export()
    kit.rights_()
    kit.tab_counts()
    kit.limits()


__all__ = ["ContextFor", "ListSample", "assert_declared_list", "sample_of"]
