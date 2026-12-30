"""What waits for me: one list over what each loaded module says is work
(``dotmac_kernel.waiting``). Rows are worked out when asked; a row opens the
record and its buttons are the record's own actions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import page_drafts
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    ActionSpec,
    FieldError,
    FieldErrors,
    FilterSpec,
    ListContext,
    ListSpec,
    VersionSpec,
    list_slot,
)
from dotmac_kernel.waiting import FREE, MINE, TEAM, WorkItem, work_items
from dotmac_kernel.web_surfaces import LocalizedText, WebPage
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from fastapi import APIRouter

CODE: Final = "staff_workspace.work"
ROUTE: Final = "my_work_list"
READ: Final = "staff_workspace.work.read"
TEAM_READ: Final = "staff_workspace.work.team"
_SLOTS: Final = ("take", "finish")
#: What a person set aside until a day, for themselves: nothing on the record.
ASIDE: Final = "aside"
_MARK: Final = "work.later:"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"staff_workspace.work.{key}", default)


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    return ColumnSpec(key, _word(f"col.{key}", label), True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("title", "What", "record_link", sortable=True, priority=1),
        _column("kind", "Kind", sortable=True, priority=2),
        _column("first", "First", "status", sortable=True, priority=2),
        _column("due", "Due", "date", sortable=True, priority=1),
        _column("since", "Since", "date", sortable=True, priority=3),
        _column("take", "Take", "record_link", priority=1),
        _column("finish", "Finish", "record_link", priority=1),
    ),
    default_sort="first",
    default_direction="asc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)


def _day(ctx: ListContext, value: date | datetime | None) -> date | None:
    if isinstance(value, datetime):
        return company_day(ctx.db, ctx.tenant_id, value)
    return value


def _row(ctx: ListContext, item: WorkItem, today: date) -> dict[str, Any]:
    due = _day(ctx, item.due)
    late = due is not None and due < today
    said = ("Overdue", "negative") if late else ("First", "warning")
    presses = {}
    for slot in _SLOTS:
        press = getattr(item, slot)
        presses[slot] = (
            None
            if press is None
            else {
                "label": press.label,
                "list": press.list_code,
                "action": press.action,
                "record": item.record_id,
                "version": press.version,
            }
        )
    return {
        "id": f"{item.source}:{item.record_id}",
        "title": {"label": item.title, "href": item.href},
        "kind": str(item.kind),
        "first": {"label": said[0], "tone": said[1]} if late or item.first else None,
        "due": due,
        "since": _day(ctx, item.since),
        **presses,
        #: overdue, then what comes first, then by when, then the oldest
        "_rank": (not late, not item.first, due or date.max),
    }


def _set_aside(ctx: ListContext) -> frozenset[str]:
    return page_drafts.kept(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), _MARK, ctx.now)


def _all(ctx: ListContext, view: str) -> list[dict[str, Any]]:
    """Every row of one view; ``ASIDE``: what was set aside, of any view."""
    views = (MINE, FREE, TEAM) if view == ASIDE else (view,)
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    aside = _set_aside(ctx)
    rows: dict[str, dict[str, Any]] = {}
    for one in views:
        if one == TEAM and not ctx.can(TEAM_READ):
            continue
        for item in work_items(ctx, one):
            row = _row(ctx, item, today)
            row["aside"] = row["id"] in aside
            if row["aside"] == (view == ASIDE):
                rows[row["id"]] = row
    return list(rows.values())


def _later(
    ctx: ListContext, record_id: str, values: Mapping[str, str], seen: Any
) -> None:
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    try:
        day = date.fromisoformat(str(values.get("until") or ""))
    except ValueError:
        day = today
    if day <= today:
        raise FieldErrors(
            {"until": FieldError(_word("later.day", "Give a later day."))}
        )
    row = _Reader().records(ctx, [record_id]).get(record_id)
    if row is None:
        raise ActionRefused(_word("later.gone", "It is no longer in your list."))
    if row["due"] is not None and day > row["due"]:  # a duty asks until done
        said = FieldError(_word("later.due", "Not after the day it is due."))
        raise FieldErrors({"until": said})
    zone = load_display(ctx.db, ctx.tenant_id).timezone
    page_drafts.keep_until(
        ctx.db,
        ctx.tenant_id,
        UUID(ctx.actor_id),
        _MARK + record_id,
        datetime.combine(day, time.min, zone),
    )


def _bring_back(
    ctx: ListContext, record_id: str, values: Mapping[str, str], seen: Any
) -> None:
    page_drafts.discard(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), _MARK + record_id)


ACTIONS: Final = (
    ActionSpec(
        code="later",
        label=_word("action.later", "Later"),
        permission=READ,
        command=_later,
        fields=(ActionField("until", _word("field.until", "Until"), "date"),),
        submit=_word("action.later_save", "Set aside"),
        refusals=(_word("later.gone", "It is no longer in your list."),),
        applies_to=lambda row: not row["aside"],
    ),
    ActionSpec(
        code="bring_back",
        label=_word("action.bring_back", "Bring back"),
        permission=READ,
        command=_bring_back,
        confirm=_word("action.bring_back.effect", "It is in your list again."),
        applies_to=lambda row: row["aside"],
    ),
)


class _Reader:
    #: Looked up by the page, or "My team" is empty for everybody (D-1455).
    permissions = frozenset({TEAM_READ})

    def _rows(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        rows = _all(ctx, query.filter_value("whose") or MINE)
        search = (query.search or "").casefold()
        if search:
            rows = [
                row
                for row in rows
                if search in f"{row['title']['label']} {row['kind']}".casefold()
            ]
        key = query.sort_by or "first"

        def order(row: dict[str, Any]) -> tuple[Any, ...]:
            if key == "first":
                return (row["_rank"], row["since"] or date.max)
            value = row[key]
            if isinstance(value, dict):
                value = value["label"]
            return (value is None, "" if value is None else str(value).casefold())

        return sorted(rows, key=order, reverse=query.sort_dir == "desc")

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._rows(ctx, query)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._rows(ctx, query))

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._rows(ctx, query)[:limit]

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = set(ids)
        found = [*_all(ctx, ASIDE)]
        found += [row for view in (MINE, FREE, TEAM) for row in _all(ctx, view)]
        return {row["id"]: row for row in found if row["id"] in wanted}


LIST: Final = ListSpec(
    code=CODE,
    title=_word("title", "What waits for me"),
    route=ROUTE,
    read=READ,
    columns=CODE,
    reader=_Reader(),
    filters=(
        FilterSpec(
            "whose",
            _word("filter.view", "Whose"),
            options=(
                (MINE, _word("view.mine", "Mine")),
                (FREE, _word("view.free", "Not taken")),
                (TEAM, _word("view.team", "My team")),
                (ASIDE, _word("view.aside", "Set aside")),
            ),
        ),
    ),
    actions=ACTIONS,
    # what is set aside is the person's own mark, so nothing to compare
    version=VersionSpec(of=lambda row: "1", read=lambda ctx, record_id: "1"),
)

router = APIRouter(tags=["web"])
list_slot(router, CODE, name=ROUTE, path="/work", permission=READ)
#: "Still missing" (`still_missing_list`), beside what waits.
list_slot(
    router,
    "staff_workspace.still_missing",
    name="still_missing",
    path="/still-missing",
    permission=READ,
)
#: What the app gave up on (`given_up_list`), for who may decide it.
list_slot(
    router,
    "staff_workspace.given_up",
    name="given_up",
    path="/given-up",
    permission="staff_workspace.given_up",
)

PAGE: Final = WebPage(ROUTE, _word("page", "What waits for me"))
