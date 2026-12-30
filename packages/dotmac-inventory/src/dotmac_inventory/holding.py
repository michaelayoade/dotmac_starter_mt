"""What a person, an installer or a vehicle holds: the stock of the one place
that names them. Giving out and bringing back are ordinary transfers."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.models import Item, StockBalance, Warehouse

HOLDERS = ("employee", "installer", "vehicle")


def _named(holder: str) -> Any:
    if holder not in HOLDERS:
        raise ValueError(f"no holder {holder!r}")
    return getattr(Warehouse, f"holder_{holder}")


def place_of(db: Session, tenant_id: UUID, holder: str, held_by: UUID) -> UUID | None:
    """The place where this holder's stock is, where one is set up."""
    return db.scalar(
        select(Warehouse.id).where(
            Warehouse.tenant_id == tenant_id,
            _named(holder) == held_by,
            Warehouse.is_active.is_(True),
        )
    )


def held(db: Session, tenant_id: UUID, holder: str, held_by: UUID) -> list[str]:
    """One line for each item the holder has, switched-off places too."""
    rows = db.execute(
        select(Item.name, StockBalance.quantity_on_hand, Item.base_uom, Warehouse.name)
        .join(
            Warehouse,
            (Warehouse.tenant_id == StockBalance.tenant_id)
            & (Warehouse.id == StockBalance.warehouse_id),
        )
        .join(
            Item,
            (Item.tenant_id == StockBalance.tenant_id)
            & (Item.id == StockBalance.item_id),
        )
        .where(
            StockBalance.tenant_id == tenant_id,
            _named(holder) == held_by,
            StockBalance.quantity_on_hand != 0,
        )
        .order_by(Item.name)
    )
    return [
        f"{quantity:f} {unit} {item} ({place})" for item, quantity, unit, place in rows
    ]


__all__ = ["HOLDERS", "held", "place_of"]
