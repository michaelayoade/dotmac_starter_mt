"""Tax's "tax.asset_years": what the confirmed yearly books say, year by year.

The figures are those kept when each run was booked and each disposal made, so
a later price or correction never changes a past year."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_assets.books import last_day
from dotmac_assets.models import (
    Asset,
    AssetBook,
    AssetDisposal,
    AssetDisposalBook,
    BookKind,
    RunStatus,
    WriteOffLine,
    WriteOffRun,
)
from dotmac_assets.writeoff import Period
from dotmac_assets.yearly import confirmed


def _by_year(run: Any, line: Any) -> list[tuple[date, Decimal, Decimal]]:
    """The line year by year, as it was kept."""
    if not line.years:
        return [(last_day(run.month), line.amount, line.value_after)]
    return [
        (
            date.fromisoformat(part["year"]),
            Decimal(part["amount"]),
            Decimal(part["value"]),
        )
        for part in line.years
    ]


def _written(
    kind: str,
    day: date,
    asset: Any,
    book: Any,
    amount: Decimal,
    value: Decimal | None,
) -> dict[str, Any]:
    return {
        "date": day,
        "kind": kind,
        "asset": asset.code,
        "what": "Written off",
        "written_off": amount,
        "value": value,
        "gain_or_loss": None,
        "currency": book.currency_code,
    }


class _Years:
    def rows(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[dict[str, Any]]:
        """One line per asset and year, and one per disposal. Only kinds whose
        figures somebody confirmed."""
        kinds = {
            kind.id: kind.name
            for kind in db.scalars(
                select(BookKind).where(
                    BookKind.tenant_id == tenant_id, BookKind.period == Period.YEAR
                )
            )
            if confirmed(db, kind)
        }
        if not kinds:
            return []
        out: list[dict[str, Any]] = []
        taken = db.execute(
            select(WriteOffRun, WriteOffLine, AssetBook, Asset)
            .join(
                WriteOffLine,
                (WriteOffLine.tenant_id == WriteOffRun.tenant_id)
                & (WriteOffLine.run_id == WriteOffRun.id),
            )
            .join(
                AssetBook,
                (AssetBook.tenant_id == WriteOffLine.tenant_id)
                & (AssetBook.id == WriteOffLine.book_id),
            )
            .join(
                Asset,
                (Asset.tenant_id == AssetBook.tenant_id)
                & (Asset.id == AssetBook.asset_id),
            )
            .where(
                WriteOffRun.tenant_id == tenant_id,
                WriteOffRun.book_kind_id.in_(kinds),
                WriteOffRun.status == RunStatus.BOOKED,
                # a run holds earlier years too, never later ones
                WriteOffRun.month >= first.replace(day=1),
            )
            .order_by(WriteOffRun.month, Asset.code)
        )
        for run, line, book, asset in taken:
            for year, amount, value in _by_year(run, line):
                if first <= year <= last:
                    out.append(
                        _written(
                            kinds[run.book_kind_id], year, asset, book, amount, value
                        )
                    )
        gone = db.execute(
            select(AssetDisposal, AssetDisposalBook, AssetBook, Asset)
            .join(
                AssetDisposalBook,
                (AssetDisposalBook.tenant_id == AssetDisposal.tenant_id)
                & (AssetDisposalBook.disposal_id == AssetDisposal.id),
            )
            .join(
                AssetBook,
                (AssetBook.tenant_id == AssetDisposalBook.tenant_id)
                & (AssetBook.asset_id == AssetDisposal.asset_id)
                & (AssetBook.book_kind_id == AssetDisposalBook.book_kind_id),
            )
            .join(
                Asset,
                (Asset.tenant_id == AssetDisposal.tenant_id)
                & (Asset.id == AssetDisposal.asset_id),
            )
            .where(
                AssetDisposal.tenant_id == tenant_id,
                AssetDisposalBook.book_kind_id.in_(kinds),
                AssetDisposal.status.not_in(("cancelled", "reversed")),
                AssetDisposal.disposed_on >= first,
            )
            .order_by(AssetDisposal.disposed_on, Asset.code)
        )
        for disposal, said, book, asset in gone:
            left = disposal.disposed_on
            # years that ended before it left have their own lines; the year of
            # leaving stays with the disposal
            at_leaving = Decimal(0)
            caught = (disposal.caught_up or {}).get(str(book.id)) or {}
            for part in caught.get("years") or ():
                year, amount = date.fromisoformat(part["year"]), Decimal(part["amount"])
                if year >= left:
                    at_leaving += amount
                elif first <= year <= last:
                    out.append(
                        _written(
                            kinds[said.book_kind_id],
                            year,
                            asset,
                            book,
                            amount,
                            Decimal(part["value"]),
                        )
                    )
            if first <= left <= last:
                out.append(
                    {
                        "date": left,
                        "kind": kinds[said.book_kind_id],
                        "asset": asset.code,
                        "what": "Disposed of",
                        "written_off": at_leaving,
                        "value": said.value,
                        "gain_or_loss": said.gain_or_loss,
                        "currency": book.currency_code,
                    }
                )
        out.sort(key=lambda row: (row["date"], row["asset"]))
        return out


YEARS = _Years()
