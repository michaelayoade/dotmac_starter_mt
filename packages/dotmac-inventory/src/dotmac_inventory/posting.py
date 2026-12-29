"""What booking and reversing a stock movement do to the locked rows.

No session here: the command road hands the locked rows, and these functions
change them and return the new ones. Every refusal is raised before the save,
so nothing is half done.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.commands import Locked
from dotmac_kernel.identity import normalize_serial
from sqlalchemy import func, select
from sqlalchemy.orm import object_session

from dotmac_inventory.contracts import (
    COUNTED_MISSING,
    REPAIRED_PIECE,
    RETURN_CAUSES,
    STOCKED,
    CostingMethod,
    DocumentKind,
    LotStatus,
    MovementKind,
    ReservationStatus,
    SerialStatus,
    TakenBackAt,
)
from dotmac_inventory.costing import Held, take_in, take_out, two_places
from dotmac_inventory.free import used_elsewhere
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    MovementSerial,
    ReturnCondition,
    Serial,
    StockBalance,
    StockDemand,
    StockDocument,
    StockDocumentLine,
    StockMovement,
    StockPostingAccounts,
    StockReservation,
    Warehouse,
)
from dotmac_inventory.service import (
    InsufficientStock,
    InventoryError,
    SerialUnavailable,
    TraceabilityRequired,
)
from dotmac_inventory.valuation import quantize

_ZERO = Decimal("0.000000")
_LOT_COST = (CostingMethod.FIFO, CostingMethod.SPECIFIC_IDENTIFICATION)


def source_of(document_id: UUID, line_id: UUID) -> str:
    return f"stock_movement:{document_id}:{line_id}"


def serials_named(line: Any) -> tuple[str, ...]:
    text = (line.serial_numbers or "").replace(",", "\n")
    found = tuple(part.strip() for part in text.splitlines() if part.strip())
    if len(set(found)) != len(found):
        raise SerialUnavailable("A serial number is named twice on one line.")
    return found


def lines_of(locked: Locked, document: StockDocument) -> list[StockDocumentLine]:
    found = [
        row for row in locked.all(StockDocumentLine) if row.document == document.id
    ]
    return sorted(found, key=lambda row: row.line)


class _Rows:
    """The locked rows of one booking, and the new ones it makes."""

    def __init__(self, locked: Locked, now: datetime) -> None:
        #: what goes out goes back to the supplier it came from
        self.to_supplier = False
        self.locked = locked
        self.now = now
        self.tenant = locked.tenant_id
        self.items = {row.id: row for row in locked.all(Item)}
        self.warehouses = {row.id: row for row in locked.all(Warehouse)}
        self.balances = {
            (row.item_id, row.warehouse_id): row for row in locked.all(StockBalance)
        }
        self.lots = {(row.item_id, row.code): row for row in locked.all(Lot)}
        self.lot_balances = {
            (row.lot_id, row.warehouse_id): row for row in locked.all(LotBalance)
        }
        self.conditions = {row.id: row for row in locked.all(ReturnCondition)}
        self.serials = {
            (row.item_id, row.serial_number): row for row in locked.all(Serial)
        }
        self.reservations = {str(row.id): row for row in locked.all(StockReservation)}
        self.new: list[Any] = []
        # What a preview shows is what booking does: nothing made here is random.
        self.document: UUID | None = None
        self.made = 0

    def piece(self, item_id: Any, number: str) -> Any:
        """The one recorded exactly so, else the one that differs only in
        capitals; more than one is refused."""
        if (exact := self.serials.get((item_id, number))) is not None:
            return exact
        wanted = normalize_serial(number)
        found = [
            row
            for (item, said), row in self.serials.items()
            if item == item_id and normalize_serial(said) == wanted
        ]
        if len(found) > 1:
            raise SerialUnavailable(
                f"More than one serial number could be meant by {number}."
            )
        return found[0] if found else None

    def item(self, item_id: UUID) -> Item:
        item = self.items.get(item_id)
        if item is None or not item.is_active:
            raise InventoryError("The item is not there or is not active.")
        if item.item_type not in STOCKED:
            raise InventoryError(f"{item.name} is not kept in stock.")
        return item

    def warehouse(self, warehouse_id: UUID | None, *, to: bool) -> Warehouse:
        found = None if warehouse_id is None else self.warehouses.get(warehouse_id)
        if found is None or not found.is_active:
            raise InventoryError("Choose an active warehouse.")
        if not (found.allows_receipts if to else found.allows_issues):
            word = "receive" if to else "send out"
            raise InventoryError(f"{found.name} does not {word} stock.")
        return found

    def balance(self, item: Item, warehouse: Warehouse) -> StockBalance:
        key = (item.id, warehouse.id)
        if key not in self.balances:
            row = StockBalance(
                id=uuid5(item.id, f"balance:{warehouse.id}"),
                tenant_id=self.tenant,
                item_id=item.id,
                warehouse_id=warehouse.id,
                quantity_on_hand=_ZERO,
                quantity_reserved=_ZERO,
                total_value=_ZERO,
                current_unit_cost=_ZERO,
                negative_allowed=warehouse.allow_negative,
            )
            self.balances[key] = row
            self.new.append(row)
        row = self.balances[key]
        # A balance already below zero keeps saying so.
        row.negative_allowed = warehouse.allow_negative or (
            row.quantity_on_hand < 0 or row.total_value < 0
        )
        return row

    def lot_balance(self, lot: Lot, warehouse: Warehouse) -> LotBalance:
        key = (lot.id, warehouse.id)
        if key not in self.lot_balances:
            row = LotBalance(
                id=uuid5(lot.id, f"balance:{warehouse.id}"),
                tenant_id=self.tenant,
                lot_id=lot.id,
                warehouse_id=warehouse.id,
                quantity_on_hand=_ZERO,
                quantity_reserved=_ZERO,
            )
            self.lot_balances[key] = row
            self.new.append(row)
        return self.lot_balances[key]

    def movement(
        self,
        *,
        kind: MovementKind,
        item: Item,
        warehouse: Warehouse,
        balance: StockBalance,
        lot_id: UUID | None,
        quantity: Decimal,
        value: Decimal,
        unit_cost: Decimal,
        difference: Decimal,
        source: str,
        day: date,
        reversal_of: UUID | None = None,
    ) -> StockMovement:
        assert self.document is not None
        self.made += 1
        row = StockMovement(
            # a movement is undone once; a document is booked once
            id=uuid5(reversal_of, "reversal")
            if reversal_of
            else uuid5(self.document, f"movement:{self.made}"),
            tenant_id=self.tenant,
            movement_group_id=self.document,
            kind=kind.value,
            item_id=item.id,
            warehouse_id=warehouse.id,
            lot_id=lot_id,
            quantity_delta=quantize(quantity),
            unit_cost=quantize(unit_cost),
            value_delta=quantize(value),
            cost_variance=quantize(difference),
            quantity_after=balance.quantity_on_hand,
            value_after=balance.total_value,
            currency_code=item.currency_code,
            source_ref=source,
            actor_ref=self.locked.actor_id[:160],
            occurred_at=datetime.combine(day, time(12), tzinfo=UTC),
            reversal_of=reversal_of,
            negative_allowed=balance.negative_allowed,
        )
        self.new.append(row)
        return row

    def link(self, movement: StockMovement, serials: Sequence[Serial]) -> None:
        for serial in serials:
            serial.last_movement_id = movement.id
            self.new.append(
                MovementSerial(
                    tenant_id=self.tenant,
                    movement_id=movement.id,
                    serial_id=serial.id,
                )
            )


def _serials_for(item: Item, quantity: Decimal, line: Any) -> tuple[str, ...]:
    numbers = serials_named(line)
    if not item.track_serials:
        if numbers:
            raise TraceabilityRequired(f"{item.name} has no serial numbers.")
        return ()
    if quantity != int(quantity) or len(numbers) != int(quantity):
        raise TraceabilityRequired(f"{item.name}: give one serial number per piece.")
    return numbers


def _held(balance: StockBalance) -> Held:
    return Held(
        Decimal(balance.quantity_on_hand),
        Decimal(balance.total_value),
        Decimal(balance.current_unit_cost),
    )


def _keep(balance: StockBalance, held: Held) -> None:
    balance.quantity_on_hand = held.quantity
    balance.total_value = held.value
    balance.current_unit_cost = max(held.unit_cost, _ZERO)


def _round_change(before: Decimal, after: Decimal) -> Decimal:
    return two_places(after) - two_places(before)


def _lots_out(
    rows: _Rows,
    item: Item,
    warehouse: Warehouse,
    quantity: Decimal,
    line: Any,
    counted: bool = False,
) -> list[tuple[Lot | None, Decimal]]:
    """Which lots give up how much. First in first out takes the oldest; a lot
    named out of turn is refused, except where a count found it short."""
    if not item.track_lots:
        if line.lot_code:
            raise TraceabilityRequired(f"{item.name} is not kept by lot.")
        return [(None, quantity)]
    held = []
    for (item_id, _), lot in rows.lots.items():
        if item_id != item.id or lot.status == LotStatus.QUARANTINED.value:
            continue
        found = rows.lot_balances.get((lot.id, warehouse.id))
        if found is not None and found.quantity_on_hand - found.quantity_reserved > 0:
            held.append((lot, found.quantity_on_hand - found.quantity_reserved))
    held.sort(key=lambda pair: (pair[0].received_at, pair[0].code))
    first_out = item.costing_method == CostingMethod.FIFO
    if line.lot_code:
        chosen = rows.lots.get((item.id, line.lot_code.strip()))
        if chosen is None or chosen.status == LotStatus.QUARANTINED.value:
            raise TraceabilityRequired(f"Lot {line.lot_code} cannot be moved.")
        if first_out and not counted and held and held[0][0].id != chosen.id:
            raise TraceabilityRequired(f"Lot {held[0][0].code} goes out first.")
        return [(chosen, quantity)]
    if not first_out:
        raise TraceabilityRequired(f"{item.name}: name the lot.")
    out: list[tuple[Lot | None, Decimal]] = []
    left = quantity
    for lot, available in held:
        used = min(left, available)
        out.append((lot, used))
        left -= used
        if not left:
            return out
    raise InsufficientStock(f"Not enough of {item.name} in its lots.")


def _held_back(rows: _Rows, item: Item, warehouse: Warehouse) -> Decimal:
    """`free.held_back`, from the rows this booking locked."""
    total = _ZERO
    held_lots = set()
    for (item_id, _), lot in rows.lots.items():
        if item_id != item.id or lot.status != LotStatus.QUARANTINED.value:
            continue
        held_lots.add(lot.id)
        found = rows.lot_balances.get((lot.id, warehouse.id))
        if found is not None:
            total += found.quantity_on_hand - found.quantity_reserved
    # pieces held one by one; those in a held lot are counted above
    total += sum(
        1
        for (item_id, _), piece in rows.serials.items()
        if item_id == item.id
        and piece.warehouse_id == warehouse.id
        and piece.status == SerialStatus.QUARANTINED.value
        and piece.lot_id not in held_lots
    )
    return total


_HOLDS = (
    ReservationStatus.RESERVED.value,
    ReservationStatus.PARTIALLY_FULFILLED.value,
    ReservationStatus.SHORT.value,
)


def _give_up(
    rows: _Rows,
    item: Item,
    warehouse: Warehouse,
    lot: Lot | None,
    amount: Decimal,
    *,
    any_lot: bool = False,
) -> Decimal:
    """Holds let go of what a count did not find, the newest first. Returns what
    is still to be let go."""
    held = sorted(
        (
            x
            for x in rows.reservations.values()
            if x.item_id == item.id
            and x.warehouse_id == warehouse.id
            and x.status in _HOLDS
            and (any_lot or x.lot_id == (None if lot is None else lot.id))
        ),
        key=lambda x: (x.created_at, x.id),
        reverse=True,
    )
    balance = rows.balance(item, warehouse)
    for row in held:
        part = min(amount, Decimal(row.quantity_remaining))
        if part <= 0:
            continue
        row.quantity_released = quantize(row.quantity_released + part)
        row.status = ReservationStatus.SHORT.value
        row.cancellation_reason = COUNTED_MISSING
        balance.quantity_reserved = quantize(balance.quantity_reserved - part)
        for one in rows.lots.values():
            if one.id == row.lot_id:
                found = rows.lot_balance(one, warehouse)
                found.quantity_reserved = quantize(found.quantity_reserved - part)
        amount -= part
    return amount


def _missing_from_holds(
    rows: _Rows,
    item: Item,
    warehouse: Warehouse,
    quantity: Decimal,
    lot_code: str | None,
) -> None:
    """A count is not refused because somebody holds what is not there."""
    lot = rows.lots.get((item.id, (lot_code or "").strip()))
    if item.track_lots and lot is not None:
        found = rows.lot_balance(lot, warehouse)
        short = quantity - (found.quantity_on_hand - found.quantity_reserved)
        _give_up(rows, item, warehouse, lot, short)
    balance = rows.balance(item, warehouse)
    short = quantity - (balance.quantity_on_hand - balance.quantity_reserved)
    short = _give_up(rows, item, warehouse, None, short)
    _give_up(rows, item, warehouse, None, short, any_lot=True)


def _take_out(
    rows: _Rows,
    item: Item,
    warehouse: Warehouse,
    quantity: Decimal,
    line: StockDocumentLine,
    *,
    kind: MovementKind,
    source: str,
    day: date,
    counted: bool = False,
    write_off: bool = False,
) -> list[tuple[Lot | None, Decimal, Decimal, Decimal, list[Serial]]]:
    """Returns (lot, quantity, value taken, booked change, serials) per movement."""
    numbers = _serials_for(item, quantity, line)
    balance = rows.balance(item, warehouse)
    reservation = None
    if line.reservation:
        reservation = rows.reservations.get(line.reservation)
        if (
            reservation is None
            or reservation.item_id != item.id
            or reservation.warehouse_id != warehouse.id
            or reservation.status
            not in (
                ReservationStatus.RESERVED.value,
                ReservationStatus.PARTIALLY_FULFILLED.value,
                ReservationStatus.SHORT.value,
            )
            or reservation.quantity_remaining < quantity
        ):
            raise InventoryError("That reservation does not cover this line.")
    own = quantity if reservation is not None else _ZERO
    # A held piece leaves stock only by a count or a correction.
    movable = [SerialStatus.AVAILABLE.value]
    if counted or write_off:
        movable.append(SerialStatus.QUARANTINED.value)
    if write_off:
        own += sum(
            1
            for number in numbers
            if (piece := rows.piece(item.id, number)) is not None
            and piece.status == SerialStatus.QUARANTINED.value
        )
    if counted:
        _missing_from_holds(rows, item, warehouse, quantity, line.lot_code)
    available = balance.quantity_on_hand - balance.quantity_reserved + own
    if not counted:
        available -= _held_back(rows, item, warehouse)
    may_go_below = (
        warehouse.allow_negative and not item.track_lots and not item.track_serials
    )
    if available < quantity and not may_go_below:
        raise InsufficientStock(
            f"{item.name}: {quantize(available)} available, {quantize(quantity)} asked."
        )
    method = CostingMethod(item.costing_method)
    parts = []
    taken_serials: list[Serial] = []
    for number in numbers:
        serial = rows.piece(item.id, number)
        if (
            serial is None
            or serial.status not in movable
            or serial.warehouse_id != warehouse.id
        ):
            raise SerialUnavailable(f"Serial number {number} is not in stock here.")
        taken_serials.append(serial)
    for lot, part in _lots_out(rows, item, warehouse, quantity, line, counted):
        cost = None
        if method == CostingMethod.STANDARD_COST:
            cost = Decimal(item.standard_cost or 0)
        elif method in _LOT_COST:
            if lot is None:
                raise TraceabilityRequired(f"{item.name}: its value needs a lot.")
            cost = Decimal(lot.unit_cost)
        before = Decimal(balance.total_value)
        change = take_out(_held(balance), part, cost)
        _keep(balance, change.after)
        if lot is not None:
            held_lot = rows.lot_balance(lot, warehouse)
            spare = held_lot.quantity_on_hand - held_lot.quantity_reserved
            if reservation is not None and reservation.lot_id == lot.id:
                spare += part
            if spare < part:
                raise InsufficientStock(f"Not enough in lot {lot.code}.")
            held_lot.quantity_on_hand = quantize(held_lot.quantity_on_hand - part)
            if reservation is not None and reservation.lot_id == lot.id:
                held_lot.quantity_reserved = quantize(held_lot.quantity_reserved - part)
        these = [s for s in taken_serials if lot is None or s.lot_id == lot.id]
        if item.track_serials and len(these) != int(part):
            raise SerialUnavailable("Those serial numbers are not of this lot.")
        movement = rows.movement(
            kind=kind,
            item=item,
            warehouse=warehouse,
            balance=balance,
            lot_id=None if lot is None else lot.id,
            quantity=-part,
            value=change.value,
            unit_cost=(-change.value / part) if part else _ZERO,
            difference=_ZERO,
            source=source,
            day=day,
        )
        rows.link(movement, these)
        parts.append(
            (
                lot,
                part,
                -change.value,
                _round_change(before, Decimal(balance.total_value)),
                these,
            )
        )
    went_back = rows.to_supplier
    for serial in taken_serials:
        serial.status = (
            SerialStatus.SENT_BACK if went_back else SerialStatus.ISSUED
        ).value
        serial.warehouse_id = None
    if reservation is not None:
        reservation.quantity_fulfilled = quantize(
            reservation.quantity_fulfilled + quantity
        )
        balance.quantity_reserved = quantize(balance.quantity_reserved - quantity)
        if reservation.quantity_remaining == 0:
            reservation.status = ReservationStatus.FULFILLED.value
            reservation.fulfilled_at = rows.now
        elif reservation.status != ReservationStatus.SHORT.value:
            reservation.status = ReservationStatus.PARTIALLY_FULFILLED.value
    return parts


def _take_in(
    rows: _Rows,
    item: Item,
    warehouse: Warehouse,
    quantity: Decimal,
    unit_cost: Decimal,
    *,
    lot_code: str | None,
    numbers: tuple[str, ...],
    kind: MovementKind,
    source: str,
    day: date,
    carried: Decimal | None = None,
    back: bool = False,
    condition: ReturnCondition | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    """Returns (value taken in, booked change, difference). ``carried`` is the
    value pieces of a transfer bring with them, so no method reprices."""
    if unit_cost < 0:
        raise InventoryError("A cost is never below zero.")
    method = CostingMethod(item.costing_method)
    paid = unit_cost
    if method == CostingMethod.STANDARD_COST and carried is None:
        if item.standard_cost is None:
            raise InventoryError(f"{item.name} has no fixed price.")
        unit_cost = Decimal(item.standard_cost)
    balance = rows.balance(item, warehouse)
    before = Decimal(balance.total_value)
    change = take_in(_held(balance), quantity, unit_cost, carried)
    _keep(balance, change.after)
    difference = quantize(change.difference + (paid - unit_cost) * quantity)
    lot = None
    if item.track_lots:
        code = (lot_code or "").strip()
        if not code:
            raise TraceabilityRequired(f"{item.name}: name the lot.")
        lot = rows.lots.get((item.id, code))
        if lot is None:
            lot = Lot(
                id=uuid5(item.id, f"lot:{code}"),
                tenant_id=rows.tenant,
                item_id=item.id,
                code=code,
                received_at=rows.now,
                unit_cost=quantize(unit_cost),
                status=LotStatus.AVAILABLE.value,
            )
            rows.lots[(item.id, code)] = lot
            rows.new.append(lot)
        elif lot.status == LotStatus.QUARANTINED.value:
            raise TraceabilityRequired(f"Lot {code} is held back.")
        elif (
            carried is None
            and method in _LOT_COST
            and quantize(lot.unit_cost) != quantize(unit_cost)
        ):
            # One lot has one cost (D-57).
            raise InventoryError(
                f"Lot {code} already has another cost. Give these a lot of their own."
            )
        held_lot = rows.lot_balance(lot, warehouse)
        held_lot.quantity_on_hand = quantize(held_lot.quantity_on_hand + quantity)
        lot.status = LotStatus.AVAILABLE.value
    elif lot_code:
        raise TraceabilityRequired(f"{item.name} is not kept by lot.")
    serials = []
    for number in numbers:
        serial = rows.piece(item.id, number)
        if serial is None:
            number = normalize_serial(number)
            serial = Serial(
                id=uuid5(item.id, f"serial:{number}"),
                tenant_id=rows.tenant,
                item_id=item.id,
                serial_number=number,
            )
            rows.serials[(item.id, serial.serial_number)] = serial
            rows.new.append(serial)
        elif (
            carried is None
            and serial.status
            not in (SerialStatus.REMOVED.value, SerialStatus.SENT_BACK.value)
            and not (
                back
                and serial.status
                in (
                    SerialStatus.ISSUED.value,
                    SerialStatus.BROKEN.value,
                    # found again
                    SerialStatus.LOST.value,
                )
            )
        ):
            raise SerialUnavailable(f"Serial number {number} is already known.")
        if carried is None:
            serial.condition = None if condition is None else condition.id
        held = condition is not None and not condition.free
        serial.status = (
            SerialStatus.QUARANTINED if held else SerialStatus.AVAILABLE
        ).value
        serial.warehouse_id = warehouse.id
        serial.lot_id = None if lot is None else lot.id
        serials.append(serial)
    movement = rows.movement(
        kind=kind,
        item=item,
        warehouse=warehouse,
        balance=balance,
        lot_id=None if lot is None else lot.id,
        quantity=quantity,
        value=change.value,
        unit_cost=unit_cost,
        difference=difference,
        source=source,
        day=day,
    )
    rows.link(movement, serials)
    return (
        change.value,
        _round_change(before, Decimal(balance.total_value)),
        difference,
    )


def _condition(rows: _Rows, item: Item, line: Any) -> ReturnCondition | None:
    if line.condition is None:
        return None
    found = rows.conditions.get(line.condition)
    if found is None or not found.active:
        raise InventoryError("Choose a condition that is in use.")
    if found.valued == TakenBackAt.NOTHING:
        raise InventoryError(
            f"{found.name}: such a piece does not go into stock. Record it as "
            "came back by its serial number."
        )
    if not item.track_serials:
        raise TraceabilityRequired(f"{item.name}: a condition is said of a piece.")
    return found


def _one_currency(rows: _Rows, lines: Sequence[StockDocumentLine]) -> None:
    held = set()
    for line in lines:
        item = rows.item(line.item)
        held.add(item.currency_code)
        if line.currency_code and line.currency_code != item.currency_code:
            raise InventoryError(f"{item.name} is valued in {item.currency_code}.")
    if len(held) > 1:
        raise InventoryError("Put items of one currency on one movement.")


def _on_hand_when_counted(
    locked: Locked, balance: StockBalance, line: StockDocumentLine
) -> Decimal:
    """What stood there when the line was last saved: what moved since is taken
    off again, so it is kept."""
    since = sum(
        (
            Decimal(row.quantity_delta)
            for row in locked.all(StockMovement)
            if row.item_id == balance.item_id
            and row.warehouse_id == balance.warehouse_id
            and row.created_at > line.updated_at
            and row.quantity_delta
        ),
        _ZERO,
    )
    return quantize(Decimal(balance.quantity_on_hand) - since)


def _count_lot(
    locked: Locked, rows: _Rows, item: Item, place: UUID, line: StockDocumentLine
) -> Decimal:
    """What the named lot held when the line was saved."""
    lot = rows.lots.get((item.id, (line.lot_code or "").strip()))
    if lot is None:
        raise TraceabilityRequired(f"{item.name}: name the lot counted.")
    held = rows.lot_balances.get((lot.id, place))
    since = sum(
        (
            Decimal(row.quantity_delta)
            for row in locked.all(StockMovement)
            if row.lot_id == lot.id
            and row.warehouse_id == place
            and row.created_at > line.updated_at
            and row.quantity_delta
        ),
        _ZERO,
    )
    return quantize((held.quantity_on_hand if held else _ZERO) - since)


def _count_pieces(
    locked: Locked,
    rows: _Rows,
    item: Item,
    place_id: UUID,
    line: StockDocumentLine,
    *,
    source: str,
    day: date,
) -> None:
    """Each number scanned is compared with each number recorded here: the ones
    not found are written off, the ones not recorded are taken in."""
    # each as it is recorded, else in the form a new one is stored in
    scanned = tuple(
        normalize_serial(n)
        if (found := rows.piece(item.id, n)) is None
        else found.serial_number
        for n in serials_named(line)
    )
    if len(set(scanned)) != len(scanned):
        raise InventoryError(f"{item.name}: a serial number is listed twice.")
    if not scanned and line.quantity:
        raise InventoryError(
            f"{item.name}: scan each number found, or enter 0 if none is there."
        )
    if any(
        row.item_id == item.id
        and row.warehouse_id == place_id
        and row.created_at > line.updated_at
        and row.quantity_delta
        for row in locked.all(StockMovement)
    ):
        raise InventoryError(f"{item.name} moved since it was counted. Count again.")
    lot = None
    if item.track_lots:
        lot = rows.lots.get((item.id, (line.lot_code or "").strip()))
        if lot is None:
            raise TraceabilityRequired(f"{item.name}: name the lot counted.")
    recorded = {
        number
        for (item_id, number), piece in rows.serials.items()
        if item_id == item.id
        and piece.warehouse_id == place_id
        and piece.status
        in (SerialStatus.AVAILABLE.value, SerialStatus.QUARANTINED.value)
        and (lot is None or piece.lot_id == lot.id)
    }
    line.expected = Decimal(len(recorded))
    line.quantity = Decimal(len(scanned))
    missing = sorted(recorded - set(scanned))
    extra = tuple(number for number in scanned if number not in recorded)
    if missing:
        place = rows.warehouse(place_id, to=False)
        gone = SimpleNamespace(
            serial_numbers="\n".join(missing),
            lot_code=None if lot is None else lot.code,
            reservation=None,
        )
        for _, _, taken, booked, _ in _take_out(
            rows,
            item,
            place,
            Decimal(len(missing)),
            gone,
            kind=MovementKind.ADJUSTMENT,
            source=source,
            day=day,
            counted=True,
        ):
            line.value -= taken
            line.booked_value += booked
    if extra:
        place = rows.warehouse(place_id, to=True)
        balance = rows.balances.get((item.id, place_id))
        cost = line.unit_cost
        if cost is None and lot is not None:
            cost = lot.unit_cost
        if cost is None:
            cost = 0 if balance is None else balance.current_unit_cost
        value, booked, difference = _take_in(
            rows,
            item,
            place,
            Decimal(len(extra)),
            Decimal(cost),
            lot_code=None if lot is None else lot.code,
            numbers=extra,
            kind=MovementKind.ADJUSTMENT,
            source=source,
            day=day,
        )
        line.value += value
        line.booked_value += booked
        line.difference += difference


def _chosen(rows: _Rows, lines: Sequence[StockDocumentLine]) -> None:
    """A lot or piece chosen from its list is written as its code, so one road
    reads it."""
    lots = {row.id: row for row in rows.lots.values()}
    pieces = {row.id: row for row in rows.serials.values()}
    for line in lines:
        if line.lot:
            lot = lots.get(line.lot)
            if lot is None or lot.item_id != line.item:
                raise TraceabilityRequired("That lot is not of this item.")
            if line.lot_code and line.lot_code.strip() != lot.code:
                raise TraceabilityRequired("Choose a lot or type a new one.")
            line.lot_code = lot.code
        if line.serial:
            piece = pieces.get(line.serial)
            if piece is None or piece.item_id != line.item:
                raise SerialUnavailable("That serial number is not of this item.")
            if line.serial_numbers and [
                normalize_serial(n) for n in serials_named(line)
            ] != [normalize_serial(piece.serial_number)]:
                raise SerialUnavailable("Choose one serial number or list several.")
            line.serial_numbers = piece.serial_number


#: The one road to a value-only movement; its cause is never typed.
PRICE_CAUSE: Final = "bill_price"


def _price(
    rows: _Rows,
    document: StockDocument,
    lines: Sequence[StockDocumentLine],
    day: date,
) -> None:
    """``quantity`` pieces cost ``unit_cost`` more (or less) than they came in
    at. The share of pieces still in stock goes to their value; the rest, and
    everything of a fixed-price item, to the price difference."""
    if document.caused_by_kind != PRICE_CAUSE:
        raise InventoryError("A price difference is booked from a bill.")
    for line in lines:
        item = rows.item(line.item)
        quantity = quantize(Decimal(line.quantity))
        if quantity <= 0 or line.unit_cost is None:
            raise InventoryError("A price difference needs a quantity and a price.")
        total = two_places(Decimal(line.unit_cost) * quantity)
        line.value = line.booked_value = _ZERO
        lot = rows.lots.get((item.id, (line.lot_code or "").strip()))
        held: list[tuple[StockBalance, Decimal]] = []
        for (item_id, warehouse_id), balance in sorted(
            rows.balances.items(), key=lambda x: str(x[0])
        ):
            if item_id != item.id:
                continue
            on_hand = Decimal(balance.quantity_on_hand)
            if lot is not None:
                found = rows.lot_balances.get((lot.id, warehouse_id))
                on_hand = _ZERO if found is None else Decimal(found.quantity_on_hand)
            if on_hand > 0:
                held.append((balance, on_hand))
        kept = min(quantity, sum((x for _, x in held), _ZERO))
        if CostingMethod(item.costing_method) == CostingMethod.STANDARD_COST:
            kept = _ZERO
        share = two_places(total * kept / quantity)
        left, pieces = share, kept
        for balance, on_hand in held:
            if pieces <= 0:
                break
            take = min(pieces, on_hand)
            part = left if take == pieces else two_places(share * take / kept)
            # a balance never goes below nought for a cheaper bill
            part = max(part, -Decimal(balance.total_value))
            left -= part
            pieces -= take
            if not part:
                continue
            before = Decimal(balance.total_value)
            balance.total_value = quantize(before + part)
            balance.current_unit_cost = max(
                quantize(balance.total_value / balance.quantity_on_hand), _ZERO
            )
            rows.movement(
                kind=MovementKind.ADJUSTMENT,
                item=item,
                warehouse=rows.warehouses[balance.warehouse_id],
                balance=balance,
                lot_id=None,
                quantity=_ZERO,
                value=part,
                unit_cost=balance.current_unit_cost,
                difference=_ZERO,
                source=source_of(document.id, line.id),
                day=day,
            )
            line.value += part
            line.booked_value += _round_change(before, balance.total_value)
        if lot is not None and line.value and kept:
            of_lot = sum((x for _, x in held), _ZERO)
            lot.unit_cost = max(
                quantize(Decimal(lot.unit_cost) + line.value / of_lot), _ZERO
            )
        line.difference = total - line.booked_value


def _let_go_for_use(rows: _Rows, document: StockDocument, lines: list[Any]) -> None:
    """Goods used for a sold line from other stock: what is held for it beyond
    what it still needs is let go, in the same save."""
    used: dict[tuple[UUID, UUID], Decimal] = {}
    for line in lines:
        if line.sold_line is not None:
            at = (line.sold_line, line.item)
            used[at] = used.get(at, _ZERO) + Decimal(line.quantity)
    db = object_session(document)
    assert db is not None or not used
    for (sold, item), quantity in used.items():
        demand = db.scalar(
            select(StockDemand).where(
                StockDemand.tenant_id == rows.tenant,
                StockDemand.line_id == sold,
                StockDemand.item == item,
            )
        )
        if demand is None:  # not noted yet: what is reserved later counts this
            continue
        holds = [
            x
            for x in rows.reservations.values()
            if x.item_id == item
            and x.status in _HOLDS
            and x.reservation_ref.startswith(f"{sold}:")
        ]
        fulfilled = db.scalar(
            select(func.sum(StockReservation.quantity_fulfilled)).where(
                StockReservation.tenant_id == rows.tenant,
                StockReservation.reservation_ref.startswith(f"{sold}:"),
                StockReservation.item_id == item,
            )
        )
        needed = (
            demand.quantity
            - Decimal(fulfilled or 0)
            - used_elsewhere(db, rows.tenant, sold, item)
            - quantity
        )
        excess = sum((x.quantity_remaining for x in holds), _ZERO) - max(needed, _ZERO)
        for row in sorted(holds, key=lambda x: (x.created_at, x.id), reverse=True):
            part = min(excess, Decimal(row.quantity_remaining))
            if part <= 0:
                continue
            excess -= part
            balance = rows.balances[(row.item_id, row.warehouse_id)]
            balance.quantity_reserved = quantize(balance.quantity_reserved - part)
            for (lot_id, warehouse_id), lot in rows.lot_balances.items():
                if lot_id == row.lot_id and warehouse_id == row.warehouse_id:
                    lot.quantity_reserved = quantize(lot.quantity_reserved - part)
            row.quantity_released = quantize(row.quantity_released + part)
            if row.quantity_remaining == 0:
                row.status = ReservationStatus.CANCELLED.value
                row.cancelled_at = rows.now
                row.cancellation_reason = "Handed out from other stock."
                row.ended_by = rows.locked.actor_id


def book(
    locked: Locked, document: StockDocument, value: Any, now: datetime
) -> list[Any]:
    rows = _Rows(locked, now)
    rows.document = document.id
    rows.to_supplier = document.caused_by_kind == "supplier_return"
    document.refused_why = None  # booked, so no old reason stays on it
    lines = lines_of(locked, document)
    if not lines:
        raise InventoryError("A stock movement needs at least one line.")
    _one_currency(rows, lines)
    _chosen(rows, lines)
    movement = DocumentKind(document.movement)
    if (
        movement in (DocumentKind.CORRECTION,)
        and not (document.explanation or "").strip()
    ):
        raise InventoryError("A correction needs an explanation.")
    day = document.happened_on
    if movement == DocumentKind.PRICE:
        _price(rows, document, lines, day)
        return rows.new
    if movement == DocumentKind.ISSUE:
        # before anything is taken: the same store may hold what is used
        _let_go_for_use(rows, document, lines)
    tallied: set[tuple[UUID, str]] = set()
    for line in lines:
        item = rows.item(line.item)
        source = source_of(document.id, line.id)
        quantity = quantize(Decimal(line.quantity))
        line.value = line.booked_value = line.difference = _ZERO
        if movement == DocumentKind.RECEIPT:
            if quantity <= 0 or line.unit_cost is None:
                raise InventoryError("A receipt needs a quantity and a cost.")
            place = rows.warehouse(document.to_warehouse, to=True)
            line.value, line.booked_value, line.difference = _take_in(
                rows,
                item,
                place,
                quantity,
                Decimal(line.unit_cost),
                lot_code=line.lot_code,
                numbers=_serials_for(item, quantity, line),
                kind=MovementKind.RECEIPT,
                source=source,
                day=day,
                back=document.caused_by_kind in RETURN_CAUSES,
                condition=_condition(rows, item, line),
            )
        elif movement == DocumentKind.ISSUE:
            if quantity <= 0:
                raise InventoryError("An issue needs a quantity.")
            place = rows.warehouse(document.from_warehouse, to=False)
            for _, _, taken, booked, _ in _take_out(
                rows,
                item,
                place,
                quantity,
                line,
                kind=MovementKind.ISSUE,
                source=source,
                day=day,
            ):
                line.value -= taken
                line.booked_value += booked
        elif movement == DocumentKind.TRANSFER:
            if quantity <= 0 or document.from_warehouse == document.to_warehouse:
                raise InventoryError("A transfer moves pieces between two warehouses.")
            start = rows.warehouse(document.from_warehouse, to=False)
            end = rows.warehouse(document.to_warehouse, to=True)
            for lot, part, taken, booked, serials in _take_out(
                rows,
                item,
                start,
                quantity,
                line,
                kind=MovementKind.TRANSFER_OUT,
                source=source,
                day=day,
            ):
                _, booked_in, _ = _take_in(
                    rows,
                    item,
                    end,
                    part,
                    quantize(taken / part),
                    lot_code=None if lot is None else lot.code,
                    numbers=tuple(s.serial_number for s in serials),
                    kind=MovementKind.TRANSFER_IN,
                    source=source,
                    day=day,
                    carried=taken,
                )
                # Only the cent two roundings can leave.
                line.booked_value += booked + booked_in
        else:
            counted = movement == DocumentKind.COUNT
            place_id = document.from_warehouse
            balance_now = rows.balances.get((item.id, place_id))
            if counted:
                if quantity < 0:
                    raise InventoryError("A count is never below zero.")
                if item.track_lots or item.track_serials:
                    key = (item.id, (line.lot_code or "").strip())
                    if key in tallied:
                        raise InventoryError(f"{item.name} is counted twice.")
                    tallied.add(key)
                if item.track_serials:
                    _count_pieces(
                        locked,
                        rows,
                        item,
                        place_id,
                        line,
                        source=source,
                        day=day,
                    )
                    continue
                if item.track_lots:
                    expected = _count_lot(locked, rows, item, place_id, line)
                elif balance_now is None:
                    expected = _ZERO
                else:
                    expected = _on_hand_when_counted(locked, balance_now, line)
                line.expected = expected
                quantity = quantize(quantity - expected)
            if not quantity:
                if not counted:
                    raise InventoryError("A correction changes a quantity.")
                continue
            if quantity > 0:
                place = rows.warehouse(place_id, to=True)
                cost = line.unit_cost
                if cost is None and item.track_lots:
                    lot = rows.lots.get((item.id, (line.lot_code or "").strip()))
                    cost = None if lot is None else lot.unit_cost
                if cost is None:
                    cost = 0 if balance_now is None else balance_now.current_unit_cost
                line.value, line.booked_value, line.difference = _take_in(
                    rows,
                    item,
                    place,
                    quantity,
                    Decimal(cost),
                    lot_code=line.lot_code,
                    numbers=_serials_for(item, quantity, line),
                    kind=MovementKind.ADJUSTMENT,
                    source=source,
                    day=day,
                )
            else:
                place = rows.warehouse(place_id, to=False)
                for _, _, taken, booked, _ in _take_out(
                    rows,
                    item,
                    place,
                    -quantity,
                    line,
                    kind=MovementKind.ADJUSTMENT,
                    source=source,
                    day=day,
                    counted=counted,
                    write_off=movement == DocumentKind.CORRECTION,
                ):
                    line.value -= taken
                    line.booked_value += booked
    return rows.new


def reverse(
    locked: Locked, document: StockDocument, value: Any, now: datetime
) -> list[Any]:
    """The exact opposite of every movement the document made, or nothing."""
    rows = _Rows(locked, now)
    rows.document = document.id
    prefix = f"stock_movement:{document.id}:"
    made = [
        row
        for row in locked.all(StockMovement)
        if row.source_ref.startswith(prefix) and row.reversal_of is None
    ]
    by_line = {
        source_of(document.id, row.id): row for row in lines_of(locked, document)
    }
    # What came in last goes back first.
    made.sort(key=lambda row: (row.quantity_delta < 0, row.id))
    for old in made:
        item = rows.items.get(old.item_id)
        warehouse = rows.warehouses.get(old.warehouse_id)
        if item is None or warehouse is None:
            raise InventoryError("The item or warehouse of this movement is gone.")
        balance = rows.balance(item, warehouse)
        quantity = -Decimal(old.quantity_delta)
        worth = -Decimal(old.value_delta)
        after = quantize(balance.quantity_on_hand + quantity)
        left = quantize(balance.total_value + worth)
        if after < balance.quantity_reserved and quantity < 0:
            if not warehouse.allow_negative or item.track_serials or item.track_lots:
                raise InsufficientStock(
                    f"{item.name}: the pieces are gone or reserved. Reverse what "
                    "came later first."
                )
        remainder = _ZERO
        if (after == 0 and left != 0) or (left < 0 and not balance.negative_allowed):
            # Value that can't stand without pieces goes to the difference.
            accounts = locked.one(StockPostingAccounts)
            if accounts is not None and accounts.books:
                if not accounts.difference_account:
                    raise InventoryError(
                        f"{item.name}: reversing would leave value without pieces. "
                        "Set the stock difference account first."
                    )
            remainder, left = left, _ZERO
            worth = quantize(worth - remainder)
        balance.quantity_on_hand = after
        balance.total_value = left
        if after > 0:
            balance.current_unit_cost = max(quantize(left / after), _ZERO)
        if old.lot_id is not None:
            lot = next(row for row in rows.lots.values() if row.id == old.lot_id)
            held_lot = rows.lot_balance(lot, warehouse)
            remaining = quantize(held_lot.quantity_on_hand + quantity)
            if remaining < held_lot.quantity_reserved:
                raise InsufficientStock(f"Lot {lot.code} has been used since.")
            held_lot.quantity_on_hand = remaining
        line = by_line.get(old.source_ref)
        serials = []
        if line is not None and item.track_serials:
            serials = [
                found
                for n in serials_named(line)
                if (found := rows.piece(item.id, n)) is not None
            ]
            for serial in serials:
                # A transfer's way back was judged on the warehouse it went to.
                came_in = quantity < 0
                gone = [
                    SerialStatus.BROKEN.value,
                    SerialStatus.LOST.value,
                    SerialStatus.SCRAPPED.value,
                ]
                if document.caused_by_kind != "supplier_return":
                    gone.append(SerialStatus.SENT_BACK.value)
                if old.kind == MovementKind.ISSUE.value and serial.status in gone:
                    # its cost stays booked: undoing would bring value back
                    raise SerialUnavailable(
                        f"Serial number {serial.serial_number} is not out any more."
                    )
                if (
                    came_in or old.kind != MovementKind.TRANSFER_OUT.value
                ) and serial.last_movement_id != old.id:
                    raise SerialUnavailable(
                        f"Serial number {serial.serial_number} has moved since."
                    )
                serial.warehouse_id = None if came_in else warehouse.id
                if came_in:
                    # a return undone: the piece is out again, not unheard of
                    state = (
                        SerialStatus.ISSUED
                        if document.caused_by_kind in RETURN_CAUSES
                        else SerialStatus.REMOVED
                    )
                    if document.caused_by_kind == REPAIRED_PIECE:
                        # the repair undone: broken again, where it was
                        state = SerialStatus.BROKEN
                        serial.warehouse_id, serial.condition = warehouse.id, None
                else:
                    was = rows.conditions.get(serial.condition)
                    state = (
                        SerialStatus.QUARANTINED
                        if was is not None and not was.free
                        else SerialStatus.AVAILABLE
                    )
                serial.status = state.value
        if line is not None and line.reservation and quantity > 0:
            held = rows.reservations.get(line.reservation)
            if held is not None:
                held.quantity_fulfilled = quantize(held.quantity_fulfilled - quantity)
                held.status = (
                    ReservationStatus.SHORT.value
                    if held.cancellation_reason == COUNTED_MISSING
                    else ReservationStatus.PARTIALLY_FULFILLED.value
                    if held.quantity_fulfilled
                    else ReservationStatus.RESERVED.value
                )
                held.fulfilled_at = None
                balance.quantity_reserved = quantize(
                    balance.quantity_reserved + quantity
                )
        if remainder and line is not None:
            line.remainder = quantize((line.remainder or _ZERO) + remainder)
        movement = rows.movement(
            kind=MovementKind(old.kind),
            item=item,
            warehouse=warehouse,
            balance=balance,
            lot_id=old.lot_id,
            quantity=quantity,
            value=worth,
            unit_cost=old.unit_cost,
            difference=quantize(remainder - Decimal(old.cost_variance)),
            source=old.source_ref,
            day=value.day or document.happened_on,
            reversal_of=old.id,
        )
        movement.note = value.reason
        rows.link(movement, serials)
    return rows.new


__all__ = ["book", "lines_of", "reverse", "serials_named", "source_of"]
