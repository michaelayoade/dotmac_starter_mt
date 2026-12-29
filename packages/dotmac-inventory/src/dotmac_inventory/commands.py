"""Reserve, cancel and expire stock, each as one command on the kernel's road.

Run them with `dotmac_kernel.commands.run_command`. The road locks the records,
checks the right of the person or job on the session, answers what already
happened and saves everything or nothing; the rules here only change the rows it
hands them.

``inventory.reservation.manage`` is the right of all three. An app that expires
reservations from a job names that right in the job's own declaration
(``JobSpec.permissions``), then runs one command and one transaction for each id
`due_reservations` gives.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.command_guard import starting_states
from dotmac_kernel.commands import Command, Effect, Equality, Locked, Move
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import (
    LotStatus,
    ReservationCancel,
    ReservationCreate,
    ReservationExpire,
    ReservationStatus,
)
from dotmac_inventory.manifest import module
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    StockBalance,
    StockReservation,
    Warehouse,
)
from dotmac_inventory.service import (
    InsufficientStock,
    InventoryError,
    InventoryNotFound,
    ReservationConflict,
    TraceabilityRequired,
    _clean,
    _quantity,
)
from dotmac_inventory.valuation import quantize

#: Reservations in these states still hold stock.
_HOLDING = (
    ReservationStatus.RESERVED.value,
    ReservationStatus.PARTIALLY_FULFILLED.value,
    ReservationStatus.SHORT.value,
)
#: A reference stays taken in these states (``uq_inventory_reservation_live``).
_LIVE = (*_HOLDING, ReservationStatus.FULFILLED.value)
_PERMISSION = "inventory.reservation.manage"
_WRITES = (StockBalance, LotBalance, StockReservation)
starting_states(StockReservation, "status", ReservationStatus.RESERVED.value)


def _stock(
    db: Session,
    tenant_id: UUID,
    item_id: UUID,
    warehouse_id: UUID,
    lot_id: UUID | None,
) -> dict[type, Sequence[UUID]]:
    """What a change to a reservation of this stock locks."""
    found: dict[type, Sequence[UUID]] = {
        Item: [item_id],
        Warehouse: [warehouse_id],
        StockBalance: db.scalars(
            select(StockBalance.id).where(
                StockBalance.tenant_id == tenant_id,
                StockBalance.item_id == item_id,
                StockBalance.warehouse_id == warehouse_id,
            )
        ).all(),
    }
    if lot_id is not None:
        found[Lot] = [lot_id]
        found[LotBalance] = db.scalars(
            select(LotBalance.id).where(
                LotBalance.tenant_id == tenant_id,
                LotBalance.lot_id == lot_id,
                LotBalance.warehouse_id == warehouse_id,
            )
        ).all()
    return found


def _find_new(
    db: Session, tenant_id: UUID, value: ReservationCreate
) -> dict[type, Sequence[UUID]]:
    named: list[tuple[Any, UUID, str]] = [
        (Item, value.item_id, "active inventory item not found"),
        (Warehouse, value.warehouse_id, "active warehouse not found"),
    ]
    if value.lot_id is not None:
        named.append((Lot, value.lot_id, "inventory lot not found"))
    for model, wanted, missing in named:
        if (
            db.scalar(
                select(model.id).where(model.tenant_id == tenant_id, model.id == wanted)
            )
            is None
        ):
            raise InventoryNotFound(missing)
    found = _stock(db, tenant_id, value.item_id, value.warehouse_id, value.lot_id)
    # quarantined lots are not free: lock them to count them out
    held = db.scalars(
        select(Lot.id).where(
            Lot.tenant_id == tenant_id,
            Lot.item_id == value.item_id,
            Lot.status == LotStatus.QUARANTINED.value,
        )
    ).all()
    if held:
        found[Lot] = sorted({*found.get(Lot, ()), *held})
        found[LotBalance] = sorted(
            {
                *found.get(LotBalance, ()),
                *db.scalars(
                    select(LotBalance.id).where(
                        LotBalance.tenant_id == tenant_id,
                        LotBalance.lot_id.in_(held),
                        LotBalance.warehouse_id == value.warehouse_id,
                    )
                ),
            }
        )
    return found


def _find_existing(
    db: Session, tenant_id: UUID, value: ReservationCancel | ReservationExpire
) -> dict[type, Sequence[UUID]]:
    row = db.execute(
        select(
            StockReservation.item_id,
            StockReservation.warehouse_id,
            StockReservation.lot_id,
        ).where(
            StockReservation.tenant_id == tenant_id,
            StockReservation.id == value.reservation_id,
        )
    ).first()
    if row is None:
        raise InventoryNotFound("stock reservation not found")
    return {**_stock(db, tenant_id, *row), StockReservation: [value.reservation_id]}


def _reserve(
    locked: Locked, value: ReservationCreate, now: datetime
) -> Sequence[StockReservation]:
    quantity = _quantity(value.quantity, "reservation quantity")
    if quantity != value.quantity:
        raise InventoryError("reservation quantity takes at most 6 decimal places")
    item, warehouse = locked.one(Item), locked.one(Warehouse)
    lot = next((x for x in locked.all(Lot) if x.id == value.lot_id), None)
    if item is None or not item.is_active:
        raise InventoryNotFound("active inventory item not found")
    if warehouse is None or not warehouse.is_active:
        raise InventoryNotFound("active warehouse not found")
    # A lot or serial may be left open: it is chosen at handing out.
    if lot is not None and lot.status == LotStatus.QUARANTINED.value:
        raise TraceabilityRequired("quarantined lot cannot move")
    if lot is not None and lot.item_id != item.id:
        raise TraceabilityRequired("lot does not belong to the item")
    balance = locked.one(StockBalance)
    # `free.free_stock`, from the rows this command locked.
    held_lots = {
        x.id for x in locked.all(Lot) if x.status == LotStatus.QUARANTINED.value
    }
    available = balance.quantity_available if balance else Decimal(0)
    available -= sum(
        (x.quantity_available for x in locked.all(LotBalance) if x.lot_id in held_lots),
        Decimal(0),
    )
    if balance is None or available < quantity:
        raise InsufficientStock(
            f"{quantize(available)} available, {quantity} requested"
        )
    if lot is not None:
        lot_balance = next(
            (x for x in locked.all(LotBalance) if x.lot_id == lot.id), None
        )
        if lot_balance is None or lot_balance.quantity_available < quantity:
            raise InsufficientStock("insufficient available quantity in lot")
        lot_balance.quantity_reserved = quantize(
            Decimal(lot_balance.quantity_reserved) + quantity
        )
    balance.quantity_reserved = quantize(Decimal(balance.quantity_reserved) + quantity)
    return [
        StockReservation(
            tenant_id=locked.tenant_id,
            item_id=item.id,
            warehouse_id=warehouse.id,
            lot_id=value.lot_id,
            demand_source=_clean(value.demand_source, "demand source"),
            reservation_ref=_clean(value.reservation_ref, "reservation reference"),
            quantity_reserved=quantity,
            quantity_fulfilled=Decimal("0"),
            quantity_released=Decimal("0"),
            status=ReservationStatus.RESERVED.value,
            actor_ref=locked.actor_id,
            expires_at=value.expires_at,
        )
    ]


def _give_back(
    locked: Locked, end: ReservationStatus, now: datetime, reason: str
) -> None:
    """Release what the reservation still holds and close it."""
    row = locked.one(StockReservation)
    balance = locked.one(StockBalance)
    lot_balance = locked.one(LotBalance)
    if (
        row is None
        or balance is None
        or (row.lot_id is not None and lot_balance is None)
    ):
        raise ReservationConflict("the reservation's stock record is missing")
    remaining = quantize(row.quantity_remaining)
    balance.quantity_reserved = quantize(Decimal(balance.quantity_reserved) - remaining)
    if lot_balance is not None:
        lot_balance.quantity_reserved = quantize(
            Decimal(lot_balance.quantity_reserved) - remaining
        )
    row.quantity_released = quantize(Decimal(row.quantity_released) + remaining)
    row.status = end.value
    row.cancelled_at = now
    row.cancellation_reason = reason
    row.ended_by = locked.actor_id


def _cancel(
    locked: Locked, value: ReservationCancel, now: datetime
) -> Sequence[StockReservation]:
    reason = _clean(value.reason, "cancellation reason")
    _give_back(locked, ReservationStatus.CANCELLED, now, reason)
    return []


def _expire(
    locked: Locked, value: ReservationExpire, now: datetime
) -> Sequence[StockReservation]:
    row = locked.one(StockReservation)
    if row is None or row.expires_at is None or row.expires_at > now:
        raise ReservationConflict(
            "This reservation has not expired.", code="wrong_state"
        )
    _give_back(locked, ReservationStatus.EXPIRED, now, "expired")
    return []


def due_reservations(db: Session, *, tenant_id: UUID, at: datetime) -> list[UUID]:
    """The reservations that hold stock past their time. Expire each on its own."""
    return list(
        db.scalars(
            select(StockReservation.id)
            .where(
                StockReservation.tenant_id == tenant_id,
                StockReservation.status.in_(_HOLDING),
                StockReservation.expires_at.is_not(None),
                StockReservation.expires_at <= at,
            )
            .order_by(StockReservation.expires_at, StockReservation.id)
        )
    )


def _reserved_agrees(balance: str, keys: tuple[str, ...]) -> str:
    """Rows of ``balance`` whose reserved quantity is not what the reservations
    holding stock still hold."""
    on = " AND ".join(f"r.{key} = b.{key}" for key in ("tenant_id", *keys))
    held = ", ".join(f"'{state}'" for state in _HOLDING)
    return (
        f"SELECT b.id, b.quantity_reserved FROM mod_inventory.{balance} b "  # noqa: S608
        f"LEFT JOIN mod_inventory.stock_reservations r ON {on} "
        f"AND r.status IN ({held}) GROUP BY b.id, b.quantity_reserved "
        "HAVING b.quantity_reserved <> coalesce(sum(r.quantity_reserved "
        "- r.quantity_fulfilled - r.quantity_released), 0)"
    )


_EQUALITIES = (
    Equality(
        "reserved on a balance is what its reservations hold",
        _reserved_agrees("stock_balances", ("item_id", "warehouse_id")),
    ),
    Equality(
        "reserved on a lot balance is what its reservations hold",
        _reserved_agrees("lot_balances", ("lot_id", "warehouse_id")),
    ),
)

RESERVE_STOCK = Command(
    name="inventory.reservation.reserve",
    module=module,
    permission=_PERMISSION,
    action="inventory.reservation.reserve",
    record=StockReservation,
    find=_find_new,
    rule=_reserve,
    writes=_WRITES,
    stamp=lambda row: (row.actor_ref, row.created_at),
    effect=Effect(
        constraint="uq_inventory_reservation_live",
        identity=lambda v: {
            "demand_source": _clean(v.demand_source, "demand source"),
            "reservation_ref": _clean(v.reservation_ref, "reservation reference"),
        },
        content=lambda v: {
            "item_id": v.item_id,
            "warehouse_id": v.warehouse_id,
            "lot_id": v.lot_id,
            "quantity_reserved": _quantity(v.quantity, "reservation quantity"),
        },
        live=_LIVE,
    ),
    equalities=_EQUALITIES,
)

_ISSUED = "This reservation was issued in full."

CANCEL_RESERVATION = Command(
    name="inventory.reservation.cancel",
    module=module,
    permission=_PERMISSION,
    action="inventory.reservation.cancel",
    record=StockReservation,
    find=_find_existing,
    rule=_cancel,
    writes=_WRITES,
    stamp=lambda row: (row.ended_by, row.cancelled_at),
    move=Move(
        record_id=lambda v: v.reservation_id,
        end=ReservationStatus.CANCELLED.value,
        from_states=_HOLDING,
        refusals={
            ReservationStatus.EXPIRED.value: "This reservation has already expired.",
            ReservationStatus.FULFILLED.value: _ISSUED,
        },
    ),
    equalities=_EQUALITIES,
)

EXPIRE_RESERVATION = Command(
    name="inventory.reservation.expire",
    module=module,
    permission=_PERMISSION,
    action="inventory.reservation.expire",
    record=StockReservation,
    find=_find_existing,
    rule=_expire,
    writes=_WRITES,
    stamp=lambda row: (row.ended_by, row.cancelled_at),
    move=Move(
        record_id=lambda v: v.reservation_id,
        end=ReservationStatus.EXPIRED.value,
        from_states=_HOLDING,
        refusals={
            ReservationStatus.CANCELLED.value: "This reservation was cancelled.",
            ReservationStatus.FULFILLED.value: _ISSUED,
        },
    ),
    equalities=_EQUALITIES,
)

__all__ = [
    "CANCEL_RESERVATION",
    "EXPIRE_RESERVATION",
    "RESERVE_STOCK",
    "due_reservations",
]
