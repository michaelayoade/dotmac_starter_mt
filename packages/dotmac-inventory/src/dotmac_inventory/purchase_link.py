"""Orders and stock know each other: a delivery takes its goods in, and what the
store lacks can be bought. Runs exactly when inventory and procurement both run.

It connects, and offers nothing: a second giver for one of these questions
refuses the start (``dotmac_procurement.ports``). What bills say of a delivery
is not known here."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from dotmac_kernel.modules import ModuleManifest
from dotmac_procurement.contracts import Refused
from dotmac_procurement.models import PurchaseOrderLine
from dotmac_procurement.ports import (
    ShortLine,
    bills_known,
    bind_asker,
    bind_level_short,
    bind_shortage,
    bind_stock,
    bind_stock_account,
    stock_item,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.free import free_stock
from dotmac_inventory.intake import STOCK_INTAKE
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    RequestStatus,
    StockLevel,
    StockPostingAccounts,
)
from dotmac_inventory.requests import available, outstanding


def today(db: Session, tenant_id: UUID) -> UUID | None:
    """The account set now, where stock is booked in a ledger."""
    accounts = db.scalars(
        select(StockPostingAccounts).where(StockPostingAccounts.tenant_id == tenant_id)
    ).first()
    if accounts is None or not accounts.books or not accounts.intake_account:
        return None
    return UUID(accounts.intake_account)


def _short(
    db: Session, tenant_id: UUID, request_id: UUID
) -> tuple[UUID | None, list[ShortLine]]:
    """What an approved material request asks that its store cannot give."""
    request = db.get(MaterialRequest, request_id)
    if request is None or request.tenant_id != tenant_id:
        raise Refused("the material request was not found")
    if request.status != RequestStatus.APPROVED:
        raise Refused("the material request is not approved")
    wanted: dict[UUID, Decimal] = {}
    for line, left in outstanding(db, tenant_id, request.id):
        wanted[line.item] = wanted.get(line.item, Decimal(0)) + left
    out = []
    for item_id, quantity in wanted.items():
        short = quantity - available(db, tenant_id, item_id, request.warehouse)
        item = db.get(Item, item_id)
        if short > 0 and item is not None:
            out.append(ShortLine(item.id, item.name, short, item.base_uom))
    return _asker(db, tenant_id, request_id), out


def _level_short(
    db: Session, tenant_id: UUID, level_id: UUID, percent: int
) -> ShortLine:
    """What brings a low level up to ``percent`` of its low mark."""
    level = db.get(StockLevel, level_id)
    if level is None or level.tenant_id != tenant_id:
        raise Refused("the stock level was not found")
    item = db.get(Item, level.item)
    free = free_stock(db, tenant_id, level.item, level.warehouse)
    wanted = level.reorder_at * percent / 100 - free
    if item is None or free > level.reorder_at or wanted <= 0:
        raise Refused("this stock is not low")
    return ShortLine(item.id, item.name, wanted, item.base_uom)


def _asker(db: Session, tenant_id: UUID, request_id: UUID) -> UUID | None:
    request = db.get(MaterialRequest, request_id)
    if request is None or request.tenant_id != tenant_id:
        return None
    return UUID(request.asked_by_ref) if request.asked_by_ref else None


def _on_todays(
    db: Session, tenant_id: UUID, order_line: UUID, before: Decimal, quantity: Decimal
) -> UUID | None:
    """The account a delivery is booked on where nobody holds bills: today's.
    With bills it is theirs to say (a bill may have come first), so goods wait
    until bills are connected to stock too: else what they clear stays open."""
    found = today(db, tenant_id)
    if found is None or not bills_known():
        return found
    line = db.get(PurchaseOrderLine, order_line)
    if line is not None and stock_item(line):
        raise Refused(
            "Supplier bills are not connected to stock: these cannot be accepted."
        )
    return found


bind_stock(STOCK_INTAKE)
bind_shortage(_short)
bind_level_short(_level_short)
bind_asker(_asker)
bind_stock_account(_on_todays)

module = ModuleManifest(
    code="inventory_procurement",
    version="0.1.0",
    joins=("inventory", "procurement"),
    effects=("none",),
)

__all__ = ["module", "today"]
