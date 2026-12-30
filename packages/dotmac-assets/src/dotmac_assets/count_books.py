"""An asset count against the books: what the counted assets are carried at,
and how much of that was not found or was found different."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import and_, select

from dotmac_assets.models import AssetBook, AssetCount, AssetCountLine

_SAID: Final = (
    ("to_do", "not counted yet", "neutral"),
    ("found", "found", "positive"),
    ("solved", "sorted out", "positive"),
    ("different", "found different", "warning"),
    ("missing", "not found", "negative"),
)


def against(rows: list[tuple[str, str | None, Any, Any]]) -> list[tuple[str, str]]:
    """(found, currency, cost, written off) per counted asset, added up: what to
    say, and its tone. An asset with nothing in the books is counted alone."""
    sums: dict[tuple[str, str], tuple[int, Decimal]] = {}
    for found, code, cost, written_off in rows:
        key = (code or "", found)
        count, worth = sums.get(key, (0, Decimal(0)))
        worth += Decimal(cost or 0) - Decimal(written_off or 0)
        sums[key] = (count + 1, worth)
    out = []
    for code in sorted({code for code, _ in sums}):
        for found, words, tone in _SAID:
            if (code, found) not in sums:
                continue
            count, worth = sums[code, found]
            carried = f"carried at {worth:,.2f} {code}" if code else "not in the books"
            out.append((f"{count} {words}, {carried}", tone))
    return out


def _entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    count = ctx.db.get(AssetCount, UUID(record_id))
    if count is None or count.tenant_id != ctx.tenant_id:
        return []
    rows = ctx.db.execute(
        select(
            AssetCountLine.found,
            AssetBook.currency_code,
            AssetBook.cost,
            AssetBook.written_off,
        )
        .outerjoin(
            AssetBook,
            and_(
                AssetBook.tenant_id == AssetCountLine.tenant_id,
                AssetBook.asset_id == AssetCountLine.asset_id,
                AssetBook.book_kind_id.is_(None),
                AssetBook.status == "active",
            ),
        )
        .where(
            AssetCountLine.tenant_id == ctx.tenant_id,
            AssetCountLine.count_id == count.id,
        )
    ).all()
    when = count.created_at or datetime.now(UTC)
    said = against([tuple(row) for row in rows])[offset : offset + limit]
    return [
        Entry(str(number), when, "", words, None, tone)
        for number, (words, tone) in enumerate(said, start=offset)
    ]


AGAINST_BOOKS: Final = EntriesSection(
    "books",
    LocalizedText("assets.section.count_books", "Against the books"),
    _entries,
    read="assets.write_off.read",
)

__all__ = ["AGAINST_BOOKS", "against"]
