"""What the money checks found once and no longer find: a declared list.

Read only. A line is shown to a person who holds the right it asked of its
reader while it was open, as on the exceptions page.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from dotmac_kernel.lists import ListContext, ListSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import func, select

from dotmac_accounting.models import MoneyFindingSolved

CODE: Final = "accounting.solved_findings"
ROUTE: Final = "solved_findings"
READ: Final = "accounting.exception.read"


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    words = LocalizedText(f"accounting.col.solved_{key}", label)
    return ColumnSpec(key, words, True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("solved_on", "No longer found", "date", sortable=True, priority=1),
        _column("record", "What was found", priority=1),
        _column("amount", "Amount"),
        _column("since", "Since", "date"),
        _column("module", "Module", priority=3),
        _column("solve", "What solves it", priority=3),
    ),
    default_sort="solved_on",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)


def _row(line: MoneyFindingSolved) -> dict[str, Any]:
    return {
        "id": str(line.id),
        "solved_on": line.solved_on,
        "record": line.record_id,
        "amount": line.amount,
        "since": line.since,
        "module": line.owner,
        "solve": line.solve,
    }


class _Reader:
    """Only the lines whose right the person holds."""

    def _mine(self, ctx: ListContext, *what: Any) -> Any:
        return select(*what).where(
            MoneyFindingSolved.tenant_id == ctx.tenant_id,
            MoneyFindingSolved.solver_right.in_(sorted(ctx.permissions)),
        )

    def _window(
        self, ctx: ListContext, query: Any, *, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        day = MoneyFindingSolved.solved_on
        ordered = self._mine(ctx, MoneyFindingSolved).order_by(
            day.desc() if query.sort_dir == "desc" else day.asc(),
            MoneyFindingSolved.id,
        )
        return [_row(r) for r in ctx.db.scalars(ordered.offset(offset).limit(limit))]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, offset=query.offset, limit=query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        counted = self._mine(ctx, func.count(MoneyFindingSolved.id))
        return int(ctx.db.scalar(counted) or 0)

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        return self._window(ctx, query, offset=0, limit=limit)

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return [row["id"] for row in self.rows(ctx, query, limit=limit)]

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = self._mine(ctx, MoneyFindingSolved).where(
            MoneyFindingSolved.id.in_(list(ids))
        )
        return {str(r.id): _row(r) for r in ctx.db.scalars(wanted)}


LIST: Final = ListSpec(
    code=CODE,
    title=LocalizedText("accounting.list.solved_findings", "Solved money exceptions"),
    route=ROUTE,
    read=READ,
    columns=CODE,
    reader=_Reader(),
)

__all__ = ["CATALOGUE", "LIST", "ROUTE"]
