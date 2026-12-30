"""Daily totals that arrived and that the posting rules book as nothing: a
declared list, read only."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from dotmac_kernel.lists import ListContext, ListSpec
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from sqlalchemy import func, select

from dotmac_accounting.models import TotalBookingNothing

CODE: Final = "accounting.totals_booking_nothing"
ROUTE: Final = "totals_booking_nothing"
READ: Final = "accounting.journal.read"
_SAID: Final = LocalizedText(
    "accounting.nothing_by_rules", "Nothing to book, by the rules"
)


def _column(key: str, label: str, kind: str = "text", **how: Any) -> ColumnSpec:
    words = LocalizedText(f"accounting.col.nothing_{key}", label)
    return ColumnSpec(key, words, True, kind=kind, **how)


CATALOGUE: Final = ColumnCatalogueSpec(
    CODE,
    (
        _column("day", "Day", "date", sortable=True, priority=1),
        _column("owner", "Module", priority=1),
        _column("number", "Total"),
        _column("currency", "Currency"),
        _column("outcome", "Outcome", priority=1),
        _column("noted_at", "Received", "date", priority=3),
    ),
    default_sort="day",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)


def _row(held: TotalBookingNothing) -> dict[str, Any]:
    return {
        "id": str(held.id),
        "day": held.day,
        "owner": held.owner,
        "number": str(held.number),
        "currency": held.currency_code,
        "outcome": _SAID.default,
        "noted_at": held.noted_at,
    }


class _Reader:
    def _of(self, ctx: ListContext, *what: Any) -> Any:
        return select(*what).where(TotalBookingNothing.tenant_id == ctx.tenant_id)

    def _window(
        self, ctx: ListContext, query: Any, *, offset: int, limit: int
    ) -> list[dict[str, Any]]:
        day = TotalBookingNothing.day
        ordered = self._of(ctx, TotalBookingNothing).order_by(
            day.desc() if query.sort_dir == "desc" else day.asc(),
            TotalBookingNothing.id,
        )
        return [_row(r) for r in ctx.db.scalars(ordered.offset(offset).limit(limit))]

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._window(ctx, query, offset=query.offset, limit=query.per_page)

    def count(self, ctx: ListContext, query: Any) -> int:
        counted = self._of(ctx, func.count(TotalBookingNothing.id))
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
        wanted = self._of(ctx, TotalBookingNothing).where(
            TotalBookingNothing.id.in_(list(ids))
        )
        return {str(r.id): _row(r) for r in ctx.db.scalars(wanted)}


LIST: Final = ListSpec(
    code=CODE,
    title=LocalizedText(
        "accounting.list.nothing_booked", "Totals with nothing to book"
    ),
    route=ROUTE,
    read=READ,
    columns=CODE,
    reader=_Reader(),
)

__all__ = ["CATALOGUE", "LIST", "ROUTE"]
