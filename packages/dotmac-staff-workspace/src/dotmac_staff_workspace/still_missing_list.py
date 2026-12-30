""" "Still missing": one list of what records lack, the kernel's own, and its line
in "What waits for me"."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import waiting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import record_shown
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.lists import ListContext, ListSpec
from dotmac_kernel.still_missing import SCAN, Lack, lacks
from dotmac_kernel.web_surfaces import LocalizedText, WebPage
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec

from dotmac_staff_workspace import work_list

CODE: Final = "staff_workspace.still_missing"
ROUTE: Final = "still_missing"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"staff_workspace.still_missing.{key}", default)


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    return ColumnSpec(key, _word(f"col.{key}", label), True, kind=kind, **how)


def _found(ctx: ListContext) -> tuple[list[Lack], list[str]]:
    return lacks(ctx, waiting.rights_holder(ctx))


def _row(one: Lack) -> dict[str, Any]:
    return {
        "id": f"{one.kind}:{one.record_id}:{one.step}",
        "record": {"label": one.title, "href": one.page},
        "kind": one.label,
        "what": one.what,
        "step": one.step,
        "who": one.who_can,
    }


def _all_rows(ctx: ListContext) -> list[dict[str, Any]]:
    """The records, and a row for each kind that was not looked at whole."""
    found, cut = _found(ctx)
    return [_row(one) for one in found] + [
        {
            "id": f"cut:{label}",
            "record": {"label": "There are more", "href": ""},
            "kind": label,
            "what": f"Only the first {SCAN} possible records were looked at",
            "step": "",
            "who": "",
        }
        for label in cut
    ]


def _written_down(ctx: ListContext, rows: Sequence[Mapping[str, Any]]) -> None:
    """What only "sees all" shows is written down, as by every list."""
    holds = waiting.rights_holder(ctx)
    viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
    by_kind: dict[str, list[str]] = {}
    for row in rows:
        kind, _, rest = row["id"].partition(":")
        if kind != "cut":
            by_kind.setdefault(kind, []).append(rest.partition(":")[0])
    for kind, ids in by_kind.items():
        record_shown(ctx.db, TenantScope(ctx.tenant_id), viewer, kind, ids)


class _Reader:
    def _rows(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        rows = _all_rows(ctx)
        column = getattr(query, "sort", "") or "kind"
        if column not in ("record", "kind", "what", "step", "who"):
            column = "kind"

        def key(row: dict[str, Any]) -> tuple[str, str]:
            value = row[column]
            text = value["label"] if column == "record" else value
            return str(text).casefold(), row["id"]

        return sorted(rows, key=key, reverse=query.sort_dir == "desc")

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        shown = self._rows(ctx, query)[query.offset : query.offset + query.per_page]
        _written_down(ctx, shown)
        return shown

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(_all_rows(ctx))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        rows = self._rows(ctx, query)[:limit]
        _written_down(ctx, rows)
        return rows

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self._rows(ctx, query)[:limit]]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> Mapping[str, Mapping[str, Any]]:
        wanted = set(ids)
        rows = _all_rows(ctx)
        return {row["id"]: row for row in rows if row["id"] in wanted}


def waits(ctx: ListContext) -> waiting.WaitingKind | None:
    """One line, for who may change what stands there."""
    found, cut = _found(ctx)
    records = {(one.kind, one.record_id) for one in found if one.changes}
    if not records:
        return None
    return waiting.WaitingKind(
        code=CODE,
        label="Still missing",
        list_code=CODE,
        filters={},
        count=min(len(records), waiting.LIMIT),
        more=bool(cut) or len(records) > waiting.LIMIT,
        oldest=None,
    )


waiting.install_waiting_source(CODE, waits)

CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("record", "Record", "record_link", sortable=True, priority=1),
        _column("kind", "Kind", sortable=True, priority=2),
        _column("what", "Still missing", sortable=True, priority=1),
        _column("step", "Stops", sortable=True, priority=2),
        _column("who", "Who can fill it", sortable=True, priority=3),
    ),
    default_sort="kind",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

PAGE: Final = WebPage(ROUTE, _word("page", "Still missing"))

LIST: Final = ListSpec(
    code=CODE,
    title=_word("title", "Still missing"),
    route=ROUTE,
    read=work_list.READ,
    columns=CODE,
    reader=_Reader(),
)

__all__ = ["CATALOGUE", "CODE", "LIST", "PAGE", "ROUTE", "waits"]
