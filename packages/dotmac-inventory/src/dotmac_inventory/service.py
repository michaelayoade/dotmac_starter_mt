"""The stock refusals and lookups.

Stock is moved by booking a stock document (`posting`) and held by the
reservation commands; nothing here moves it.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import LotStatus
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    StockBalance,
    Warehouse,
)
from dotmac_inventory.valuation import quantize


class InventoryError(BadRequestError, ValueError):
    """Base error for a refused inventory decision."""


class InventoryNotFound(NotFoundError, InventoryError):
    """A tenant-local inventory entity was not found."""


class InventoryConflict(ConflictError, InventoryError):
    """A tenant-local inventory identity conflicts with an existing row."""


class InsufficientStock(ConflictError, InventoryError):
    """A movement or reservation would consume unavailable stock."""


class TraceabilityRequired(InventoryError):
    """The item's lot/serial contract was not satisfied."""


class SerialUnavailable(ConflictError, InventoryError):
    """A serial is duplicated, absent, or not available at the warehouse."""


class ReservationConflict(ConflictError, InventoryError):
    """A reservation identity or lifecycle transition conflicts."""


def _clean(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise InventoryError(f"{label} must not be blank")
    return cleaned


def _quantity(value: Decimal, label: str = "quantity") -> Decimal:
    normalized = quantize(Decimal(value))
    if normalized <= 0:
        raise InventoryError(f"{label} must be positive")
    return normalized


def _money(value: Decimal, label: str = "unit cost") -> Decimal:
    normalized = quantize(Decimal(value))
    if normalized < 0:
        raise InventoryError(f"{label} cannot be negative")
    return normalized


def _currency(value: str) -> str:
    normalized = _clean(value, "currency code").upper()
    if len(normalized) != 3 or not normalized.isalpha():
        raise InventoryError("currency code must be a three-letter code")
    return normalized


def _item(db: Session, tenant_id: UUID, item_id: UUID) -> Item:
    row = db.scalar(
        select(Item)
        .where(Item.tenant_id == tenant_id, Item.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or not row.is_active:
        raise InventoryNotFound("active inventory item not found")
    return row


def _warehouse(db: Session, tenant_id: UUID, warehouse_id: UUID) -> Warehouse:
    row = db.scalar(
        select(Warehouse)
        .where(Warehouse.tenant_id == tenant_id, Warehouse.id == warehouse_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or not row.is_active:
        raise InventoryNotFound("active warehouse not found")
    return row


def _balance(
    db: Session, tenant_id: UUID, item_id: UUID, warehouse_id: UUID
) -> StockBalance:
    row = db.scalar(
        select(StockBalance)
        .where(
            StockBalance.tenant_id == tenant_id,
            StockBalance.item_id == item_id,
            StockBalance.warehouse_id == warehouse_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise InventoryNotFound("nothing is kept of this item in this warehouse")
    return row


def _lot_by_id(db: Session, tenant_id: UUID, lot_id: UUID) -> Lot:
    row = db.scalar(
        select(Lot)
        .where(Lot.tenant_id == tenant_id, Lot.id == lot_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise InventoryNotFound("inventory lot not found")
    if row.status == LotStatus.QUARANTINED.value:
        raise TraceabilityRequired("quarantined lot cannot move")
    return row


def _lot_balance(
    db: Session,
    *,
    tenant_id: UUID,
    lot_id: UUID,
    warehouse_id: UUID,
) -> LotBalance:
    row = db.scalar(
        select(LotBalance)
        .where(
            LotBalance.tenant_id == tenant_id,
            LotBalance.lot_id == lot_id,
            LotBalance.warehouse_id == warehouse_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise InventoryNotFound("nothing of this lot is kept in this warehouse")
    return row


__all__ = [
    "InsufficientStock",
    "InventoryConflict",
    "InventoryError",
    "InventoryNotFound",
    "ReservationConflict",
    "SerialUnavailable",
    "TraceabilityRequired",
]
