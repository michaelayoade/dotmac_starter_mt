"""Written off in full: worked out from the book, never a state of the thing.

A van written off in full still drives, and can be faulty or repaired."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.datasets import ColumnType, Use
from dotmac_kernel.lists import FilterSpec
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import aliased

from dotmac_assets.models import Asset, AssetBook, BookKind
from dotmac_assets.writeoff import Period
from dotmac_assets.yearly import confirmed


def written_off_in_full(book: AssetBook) -> bool:
    return book.written_off > 0 and book.written_off >= book.cost - book.residual_value


def _in_full() -> Any:
    return and_(
        AssetBook.book_kind_id.is_(None),
        AssetBook.written_off > 0,
        AssetBook.written_off >= AssetBook.cost - AssetBook.residual_value,
    )


def _read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    found = db.scalars(
        select(AssetBook.asset_id).where(
            AssetBook.tenant_id == scope.tenant_id,
            AssetBook.asset_id.in_(list(ids)),
            _in_full(),
        )
    )
    full = set(found)
    return {one: "yes" if one in full else "no" for one in ids}


def _without(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """Per further kind, the assets in use that have no such book: a kind looks
    complete while older assets are still to be opened."""
    held = aliased(AssetBook)
    out = {}
    for kind_id in ids:
        out[kind_id] = str(
            db.scalar(
                select(func.count())
                .select_from(AssetBook)
                .where(
                    AssetBook.tenant_id == scope.tenant_id,
                    AssetBook.book_kind_id.is_(None),
                    AssetBook.status == "active",
                    AssetBook.start_on.is_not(None),
                    ~exists().where(
                        held.tenant_id == AssetBook.tenant_id,
                        held.asset_id == AssetBook.asset_id,
                        held.book_kind_id == kind_id,
                        held.status == "active",
                    ),
                )
            )
        )
    return out


WITHOUT_THE_BOOK = computed(
    "assets_without_it",
    "Assets in use without it",
    _without,
    uses=Use.LIST | Use.PAGE,
)


def _figures(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """Of a kind written off by the year: whether its figures are confirmed."""
    kinds = db.scalars(
        select(BookKind).where(
            BookKind.tenant_id == scope.tenant_id, BookKind.id.in_(list(ids))
        )
    )
    said = {
        kind.id: ("Confirmed" if confirmed(db, kind) else "Not confirmed")
        for kind in kinds
        if kind.period == Period.YEAR
    }
    return {one: said.get(one, "") for one in ids}


FIGURES = computed(
    "figures_confirmed", "Yearly figures", _figures, uses=Use.LIST | Use.PAGE
)


#: Only the ledger's book says it.
WRITTEN_OFF_IN_FULL = computed(
    "written_off_in_full",
    "Written off in full",
    _read,
    type=ColumnType.CHOICE,
    choices=(("yes", "Yes"), ("no", "No")),
    uses=Use.LIST | Use.PAGE,
)


def _with(scope: Any, value: str) -> Any:
    """The assets the ledger's book has, or has not, written off in full."""
    if value not in ("yes", "no"):
        raise ValueError("yes or no")
    full = select(AssetBook.asset_id).where(
        AssetBook.tenant_id == scope.tenant_id, _in_full()
    )
    held = Asset.id.in_(full) if value == "yes" else Asset.id.not_in(full)
    return select(Asset.id).where(Asset.tenant_id == scope.tenant_id, held)


WRITTEN_OFF_FILTER = among("written_off", _with)
WRITTEN_OFF_FILTER_WORDS = FilterSpec(
    "written_off",
    LocalizedText("assets.filter.written_off", "Written off in full"),
    common=False,
    options=(
        ("yes", LocalizedText("assets.filter.written_off.yes", "Yes")),
        ("no", LocalizedText("assets.filter.written_off.no", "No")),
    ),
)
