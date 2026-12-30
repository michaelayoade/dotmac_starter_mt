"""The ledger accounts stock books on by name (``accounting.held_accounts``)."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_inventory.accounts import GROUPED
from dotmac_inventory.models import (
    Item,
    ItemCategory,
    StockBalance,
    StockPostingAccounts,
)

_FIELDS = (
    "stock_account",
    "cost_account",
    "intake_account",
    "adjustment_account",
    "difference_account",
)


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    """The company's set, the groups and items with accounts of their own; not running
    while stock is booked in no ledger. An item's also
    stops once it is inactive and none is left."""
    out: dict[str, tuple[str, bool]] = {}

    def hold(account: object, who: str, running: bool) -> None:
        ref = str(account or "").strip().lower()
        if ref and (running or ref not in out):
            out[ref] = (who, running)

    books = True
    for row in db.scalars(
        select(StockPostingAccounts).where(StockPostingAccounts.tenant_id == tenant_id)
    ):
        books = row.books
        for field in _FIELDS:
            hold(getattr(row, field), "the stock account set", row.books)
    for group in db.scalars(
        select(ItemCategory).where(ItemCategory.tenant_id == tenant_id)
    ):
        for field, _label in GROUPED:
            hold(getattr(group, field), f"the item group {group.name}", books)
    stocked = set(
        db.scalars(
            select(StockBalance.item_id).where(
                StockBalance.tenant_id == tenant_id,
                StockBalance.quantity_on_hand != 0,
            )
        )
    )
    items = db.execute(
        select(
            Item.id, Item.name, Item.stock_account, Item.cost_account, Item.is_active
        ).where(
            Item.tenant_id == tenant_id,
            or_(Item.stock_account.is_not(None), Item.cost_account.is_not(None)),
        )
    )
    for item_id, name, stock, cost, active in items:
        for account in (stock, cost):
            hold(account, f"the item {name}", (active or item_id in stocked) and books)
    return out
