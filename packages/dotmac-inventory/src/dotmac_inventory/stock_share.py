"""The stock as a list another application reads through the integrator.

Items, the free quantity of each item in each place, and the free serial
numbers, each row under an id of this list. Never cost, value, accounts,
suppliers or who holds a place. A place is shared only while it is active,
sends out, has no holder and is not the one for goods on the way. A serial
enters when it is free; used later it stays, as not free and without a place.
A job keeps the list up to date and writes only what changed, and the time it
finished.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_inventory.contracts import ItemType, LotStatus, SerialStatus
from dotmac_inventory.free import free_stock
from dotmac_inventory.models import (
    Item,
    ItemCategory,
    Lot,
    Serial,
    StockBalance,
    StockShare,
    Warehouse,
)

RESOURCE: Final = "stock"
READ_SCOPE: Final = "inventory.stock_share.read"
_TEXTS: Final = (
    "kind",
    "sku",
    "name",
    "unit",
    "category",
    "place_code",
    "place_name",
    "serial_number",
)
_FLAGS: Final = ("stocked", "serial_tracked", "free", "active")
_FIELDS: Final = frozenset((*_TEXTS, *_FLAGS, "quantity", "as_at"))


def _said(row: Any) -> Mapping[str, Any]:
    return {
        **{field: getattr(row, field) for field in (*_TEXTS, *_FLAGS)},
        "quantity": None if row.quantity is None else str(row.quantity),
        "as_at": None if row.as_at is None else row.as_at.isoformat(),
    }


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=StockShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a row stays and changes its state
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def _shared_places(db: Any, tenant_id: UUID) -> dict[UUID, Any]:
    """Nobody's own place, active, that sends out and is not the transit one."""
    found = db.scalars(
        select(Warehouse).where(
            Warehouse.tenant_id == tenant_id,
            Warehouse.is_active.is_(True),
            Warehouse.allows_issues.is_(True),
            Warehouse.holds_transit.is_(False),
            Warehouse.holder_employee.is_(None),
            Warehouse.holder_installer.is_(None),
            Warehouse.holder_vehicle.is_(None),
        )
    )
    return {place.id: place for place in found}


def refresh(db: Any, tenant_id: UUID, now: datetime) -> int:
    """Bring the list up to the stock; how many rows changed or are new."""
    held: dict[UUID, Any] = {
        row.id: row
        for row in db.scalars(
            select(StockShare).where(StockShare.tenant_id == tenant_id)
        )
    }
    changed = 0

    def keep(kind: str, key: object, **values: Any) -> UUID:
        nonlocal changed
        row_id = uuid.uuid5(tenant_id, f"stock_share:{kind}:{key}")
        row = held.get(row_id)
        new = row is None
        if new:
            row = held[row_id] = StockShare(id=row_id, tenant_id=tenant_id, kind=kind)
            db.add(row)
        # an unchanged value is not written, so the version stays
        differs = {k: v for k, v in values.items() if getattr(row, k) != v}
        write_fields(StockShare, row, differs)
        changed += int(new or bool(differs))
        return row_id

    categories = dict(
        db.execute(
            select(ItemCategory.id, ItemCategory.name).where(
                ItemCategory.tenant_id == tenant_id
            )
        ).all()
    )
    items = {
        item.id: item
        for item in db.scalars(select(Item).where(Item.tenant_id == tenant_id))
    }

    def about(item: Any) -> dict[str, Any]:
        return {
            "sku": item.sku,
            "name": item.name,
            "unit": item.base_uom,
            "category": categories.get(item.category_id),
            "stocked": item.item_type == ItemType.STOCK,
            "serial_tracked": item.track_serials,
        }

    for item in items.values():
        keep("item", item.id, active=item.is_active, **about(item))

    places = _shared_places(db, tenant_id)

    def at(place: Any) -> dict[str, Any]:
        return {"place_code": place.code, "place_name": place.name}

    nowhere = {"place_code": None, "place_name": None}

    levels = set()
    for item_id, place_id in db.execute(
        select(StockBalance.item_id, StockBalance.warehouse_id).where(
            StockBalance.tenant_id == tenant_id
        )
    ).all():
        if place_id not in places:
            continue
        levels.add(
            keep(
                "level",
                f"{item_id}:{place_id}",
                active=True,
                quantity=free_stock(db, tenant_id, item_id, place_id),
                **about(items[item_id]),
                **at(places[place_id]),
            )
        )

    serials = set()
    for serial, lot_status in db.execute(
        select(Serial, Lot.status)
        .outerjoin(Lot, Lot.id == Serial.lot_id)
        .where(
            Serial.tenant_id == tenant_id,
            Serial.status == SerialStatus.AVAILABLE.value,
        )
    ).all():
        if serial.warehouse_id not in places:
            continue
        if lot_status == LotStatus.QUARANTINED.value:
            continue
        serials.add(
            keep(
                "serial",
                serial.id,
                serial_number=serial.serial_number,
                free=True,
                active=True,
                **about(items[serial.item_id]),
                **at(places[serial.warehouse_id]),
            )
        )

    # what no longer qualifies stays, without its number or its place
    for row_id, row in list(held.items()):
        if row.kind == "level" and row_id not in levels:
            gone: dict[str, Any] = {"active": False, "quantity": None, **nowhere}
        elif row.kind == "serial" and row_id not in serials:
            gone = {"free": False, **nowhere}
        else:
            continue
        differs = {k: v for k, v in gone.items() if getattr(row, k) != v}
        write_fields(StockShare, row, differs)
        changed += int(bool(differs))

    finished = changed
    keep("as_at", "", name="Stock as at", as_at=now)
    db.flush()
    return finished


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    changed = refresh(db, scope.tenant_id, datetime.now(UTC))
    return outcome(counters={"stock_rows": changed})


__all__ = ["DECLARATION", "READ_SCOPE", "RESOURCE", "job", "refresh", "router"]
