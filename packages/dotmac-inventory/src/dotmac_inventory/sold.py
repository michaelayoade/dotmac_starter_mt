"""What another module sold, for an item the stock keeps.

A sold line is noted once, by its id, and reserved by the task its event queues.
A job tops reservations up as stock arrives and catches what a task could not
take; being short stops nothing. Handing out is an
ordinary issue a person books against the reservation, and what that fulfilled
is what was delivered.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import (
    SOLD_CAUSE,
    STOCKED,
    DocumentKind,
    DocumentStatus,
    ReservationCancel,
    ReservationCreate,
    ReservationExpire,
    ReservationStatus,
)
from dotmac_inventory.events import CancelledArgs, SoldLineArgs
from dotmac_inventory.free import free_stock, used_elsewhere
from dotmac_inventory.models import (
    Item,
    SaleCancellation,
    StockBalance,
    StockDemand,
    StockDocument,
    StockDocumentLine,
    StockReservation,
    Warehouse,
)
from dotmac_inventory.returns_in import starting_conditions
from dotmac_inventory.settings import SALE_HOLD_DAYS

#: Whose references the reservations carry: ``<line id>:<number>``.
SOURCE = "sales"
CAUSE = SOLD_CAUSE
_HOLDING = (
    ReservationStatus.RESERVED.value,
    ReservationStatus.PARTIALLY_FULFILLED.value,
    ReservationStatus.SHORT.value,
)


def _item(db: Session, tenant_id: UUID, ref: str) -> Item | None:
    """The item a catalogue reference names: its code, or its id."""
    found = db.scalar(select(Item).where(Item.tenant_id == tenant_id, Item.sku == ref))
    if found is not None:
        return found
    try:
        row = db.get(Item, UUID(ref))
    except ValueError:
        return None
    return row if row is not None and row.tenant_id == tenant_id else None


def _demand(db: Session, tenant_id: UUID, line_id: UUID) -> StockDemand | None:
    return db.scalar(
        select(StockDemand).where(
            StockDemand.tenant_id == tenant_id, StockDemand.line_id == line_id
        )
    )


def _as_task(db: Session, tenant_id: UUID) -> ListContext:
    """The task asks as itself, with the right it declares."""
    now = datetime.now(UTC)
    return ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)


def _was_cancelled(db: Session, tenant_id: UUID, *refs: UUID) -> bool:
    return (
        db.scalar(
            select(SaleCancellation.id)
            .where(
                SaleCancellation.tenant_id == tenant_id,
                SaleCancellation.ref_id.in_(refs),
            )
            .limit(1)
        )
        is not None
    )


def take_sold(db: Session, args: SoldLineArgs, context: Any) -> None:
    tenant_id = context.tenant_id
    if _was_cancelled(db, tenant_id, args.order_id, args.line_id):
        return
    demand = _demand(db, tenant_id, args.line_id)
    if demand is None:
        item = _item(db, tenant_id, args.catalogue_ref or "")
        if item is None or item.item_type not in STOCKED or args.quantity <= 0:
            return
        demand = StockDemand(
            tenant_id=tenant_id,
            order_id=args.order_id,
            line_id=args.line_id,
            item=item.id,
            quantity=args.quantity,
        )
        db.add(demand)
        db.flush()
    if not demand.cancelled:
        reserve(_as_task(db, tenant_id), demand)


def _cancel(db: Session, tenant_id: UUID, ref: UUID, *where: Any) -> None:
    if not _was_cancelled(db, tenant_id, ref):
        db.add(SaleCancellation(tenant_id=tenant_id, ref_id=ref))
    ctx = _as_task(db, tenant_id)
    for demand in db.scalars(
        select(StockDemand).where(StockDemand.tenant_id == tenant_id, *where)
    ):
        demand.cancelled = True
        db.flush()
        release(ctx, demand, "job")


def free_cancelled(db: Session, args: CancelledArgs, context: Any) -> None:
    _cancel(
        db,
        context.tenant_id,
        args.order_id,
        StockDemand.order_id == args.order_id,
    )


def free_cancelled_line(db: Session, args: CancelledArgs, context: Any) -> None:
    if args.line_id is None:
        raise ValueError("a cancelled line is named by its line_id")
    _cancel(db, context.tenant_id, args.line_id, StockDemand.line_id == args.line_id)


def reservations(db: Session, tenant_id: UUID, line_id: UUID) -> list[StockReservation]:
    return list(
        db.scalars(
            select(StockReservation)
            .where(
                StockReservation.tenant_id == tenant_id,
                StockReservation.demand_source == SOURCE,
                StockReservation.reservation_ref.startswith(f"{line_id}:"),
            )
            .order_by(StockReservation.reservation_ref)
        )
    )


def _held(row: StockReservation) -> Decimal:
    if row.status not in _HOLDING:
        return Decimal(0)
    return row.quantity_reserved - row.quantity_fulfilled - row.quantity_released


def delivered(rows: Iterable[StockReservation]) -> Decimal:
    return sum((x.quantity_fulfilled for x in rows), Decimal(0))


def handed_out(
    db: Session,
    tenant_id: UUID,
    demand: StockDemand,
    rows: Iterable[StockReservation],
) -> Decimal:
    """What the line has had: from its holds, and from other stock."""
    return delivered(rows) + used_elsewhere(db, tenant_id, demand.line_id, demand.item)


def held(rows: Iterable[StockReservation]) -> Decimal:
    return sum((_held(x) for x in rows), Decimal(0))


def _store(db: Session, tenant_id: UUID, item: UUID) -> tuple[UUID, Decimal] | None:
    """The default warehouse while it has any free, else the active one with
    most of it free."""
    usual = db.scalar(
        select(Warehouse.id).where(
            Warehouse.tenant_id == tenant_id, Warehouse.is_default
        )
    )
    best: tuple[UUID, Decimal] | None = None
    for balance in db.scalars(
        select(StockBalance)
        .join(Warehouse, Warehouse.id == StockBalance.warehouse_id)
        .where(
            StockBalance.tenant_id == tenant_id,
            StockBalance.item_id == item,
            Warehouse.is_active.is_(True),
        )
        .order_by(StockBalance.warehouse_id)
    ):
        free = free_stock(db, tenant_id, item, balance.warehouse_id)
        if free <= 0:
            continue
        if balance.warehouse_id == usual:
            return (balance.warehouse_id, free)
        if best is None or free > best[1]:
            best = (balance.warehouse_id, free)
    return best


#: A hold that ended this way waits for a person; no job takes it again.
_WAITS = {
    ReservationStatus.SHORT.value: "Counted missing",
    ReservationStatus.EXPIRED.value: "Hold lapsed",
}

#: Who sold an order, which only the application knows.
_seller: Callable[[Session, UUID, UUID], UUID | None] | None = None


def bind_seller(seller: Callable[[Session, UUID, UUID], UUID | None] | None) -> None:
    """``seller(db, tenant_id, order_id) -> party id or None``."""
    global _seller
    _seller = seller


def seller_of(db: Session, tenant_id: UUID, order_id: UUID) -> UUID | None:
    return None if _seller is None else _seller(db, tenant_id, order_id)


def lapse(ctx: ListContext, demand: StockDemand) -> list[StockReservation]:
    """Let go the holds past their day. Returns the ones let go now."""
    lapsed = [
        row
        for row in reservations(ctx.db, ctx.tenant_id, demand.line_id)
        if _held(row) > 0 and row.expires_at is not None and row.expires_at <= ctx.now
    ]
    for row in lapsed:
        run_command(
            ctx,
            _commands().EXPIRE_RESERVATION,
            ReservationExpire(row.id),
            Key("job", f"lapse:{row.id}"),
        )
    return lapsed


def release(ctx: ListContext, demand: StockDemand, kind: str) -> None:
    for row in reservations(ctx.db, ctx.tenant_id, demand.line_id):
        if _held(row) > 0:
            run_command(
                ctx,
                _commands().CANCEL_RESERVATION,
                ReservationCancel(row.id, "The order was cancelled."),
                Key(kind, f"release:{row.id}" if kind == "job" else uuid4().hex),
            )


def _commands() -> Any:
    # they import the manifest, which names this module
    from dotmac_inventory import commands

    return commands


def reserve(ctx: ListContext, demand: StockDemand) -> None:
    item = ctx.db.get(Item, demand.item)
    if item is None:
        return
    rows = reservations(ctx.db, ctx.tenant_id, demand.line_id)
    if any(x.status in _WAITS for x in rows):
        return
    had = handed_out(ctx.db, ctx.tenant_id, demand, rows)
    # a hold made while the goods went out another way stays over: let go of it
    over = held(rows) - max(demand.quantity - had, Decimal(0))
    if over > 0:
        for row in sorted(rows, key=lambda x: (x.created_at, x.id), reverse=True):
            if over <= 0:
                break
            if _held(row) > 0:
                over -= _held(row)
                run_command(
                    ctx,
                    _commands().CANCEL_RESERVATION,
                    ReservationCancel(row.id, "Handed out from other stock."),
                    Key("job", f"release-over:{row.id}"),
                )
        rows = reservations(ctx.db, ctx.tenant_id, demand.line_id)
    missing = demand.quantity - had - held(rows)
    store = _store(ctx.db, ctx.tenant_id, demand.item)
    if missing <= 0 or store is None:
        return
    number = len(rows) + 1
    days = resolve(ctx.db, SALE_HOLD_DAYS, tenant_id=ctx.tenant_id)
    try:
        run_command(
            ctx,
            _commands().RESERVE_STOCK,
            ReservationCreate(
                demand.item,
                store[0],
                min(missing, store[1]),
                f"{demand.line_id}:{number}",
                expires_at=ctx.now + timedelta(days=days) if days else None,
                demand_source=SOURCE,
            ),
            Key("job", f"sold:{demand.line_id}:{number}"),
        )
    except ConflictError:
        return  # somebody took it first: it stays short until the next run


def reserve_job(
    db: Session,
    scope: Any,
    run_context: Any,
    tell: Callable[[Session, UUID, StockDemand, StockReservation], None] | None = None,
) -> Any:
    now = datetime.now(UTC)
    ctx = ListContext(
        db, scope.tenant_id, None, running_job() or "", now, audience=STAFF
    )
    # a new company has its usual return conditions within minutes
    starting_conditions(ctx)
    seen = 0
    for demand in db.scalars(
        select(StockDemand)
        .where(StockDemand.tenant_id == scope.tenant_id)
        .order_by(StockDemand.created_at, StockDemand.id)
    ):
        seen += 1
        if not demand.cancelled and _was_cancelled(
            db, scope.tenant_id, demand.order_id, demand.line_id
        ):
            demand.cancelled = True
            db.flush()
        if demand.cancelled:
            release(ctx, demand, "job")
        else:
            for row in lapse(ctx, demand):
                if tell is not None:
                    tell(db, scope.tenant_id, demand, row)
            reserve(ctx, demand)
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="reserved", counters={"lines": seen})


# ------------------------------------------------------------ declared actions


def _own_demand(ctx: ListContext, record_id: UUID) -> StockDemand:
    demand = ctx.db.get(StockDemand, record_id)
    if demand is None or demand.tenant_id != ctx.tenant_id:
        raise ConflictError("The order line was not found.", code="blocked")
    return demand


def prepare_delivery(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A draft issue of what is held, one for each warehouse."""
    demand = _own_demand(ctx, record_id)
    waiting = ctx.db.scalar(
        select(StockDocument.id)
        .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
        .where(
            StockDocument.tenant_id == ctx.tenant_id,
            StockDocument.caused_by_kind == CAUSE,
            StockDocument.status == DocumentStatus.DRAFT,
            StockDocumentLine.cause_line == str(demand.line_id),
        )
        .limit(1)
    )
    by_store: dict[UUID, list[StockReservation]] = {}
    for row in reservations(ctx.db, ctx.tenant_id, demand.line_id):
        if _held(row) > 0:
            by_store.setdefault(row.warehouse_id, []).append(row)
    if demand.cancelled or waiting is not None or not by_store:
        raise ConflictError("Nothing is waiting to be handed out.", code="blocked")
    for warehouse, rows in by_store.items():
        document = StockDocument(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            movement=DocumentKind.ISSUE,
            happened_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
            from_warehouse=warehouse,
            caused_by_kind=CAUSE,
        )
        ctx.db.add(document)
        ctx.db.flush()
        for number, row in enumerate(rows, start=1):
            ctx.db.add(
                StockDocumentLine(
                    tenant_id=ctx.tenant_id,
                    document=document.id,
                    line=number,
                    item=demand.item,
                    quantity=_held(row),
                    reservation=str(row.id),
                    cause_line=str(demand.line_id),
                )
            )
    ctx.db.flush()


def release_action(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    demand = _own_demand(ctx, record_id)
    demand.cancelled = True
    ctx.db.flush()
    release(ctx, demand, "form")


def reserve_again(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A person decided: what is short or lapsed is asked for again."""
    demand = _own_demand(ctx, record_id)
    waiting = [
        x
        for x in reservations(ctx.db, ctx.tenant_id, demand.line_id)
        if x.status in _WAITS
    ]
    if demand.cancelled or not waiting:
        raise ConflictError("Nothing is waiting for a decision.", code="blocked")
    for row in waiting:
        if row.status == ReservationStatus.SHORT.value and row.quantity_remaining > 0:
            row.status = (
                ReservationStatus.PARTIALLY_FULFILLED.value
                if row.quantity_fulfilled
                else ReservationStatus.RESERVED.value
            )
        else:
            row.status = ReservationStatus.CANCELLED.value
            row.cancelled_at = row.cancelled_at or ctx.now
            row.ended_by = row.ended_by or ctx.actor_id
    ctx.db.flush()
    reserve(ctx, demand)


# ------------------------------------------------------------ columns and work


def _column(
    db: Session, tenant_id: UUID, ids: Iterable[UUID], answer: Any
) -> dict[UUID, Any]:
    out = {}
    for demand in db.scalars(
        select(StockDemand).where(
            StockDemand.tenant_id == tenant_id, StockDemand.id.in_(list(ids))
        )
    ):
        out[demand.id] = answer(demand, reservations(db, tenant_id, demand.line_id))
    return out


def waits_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    def said(demand: StockDemand, rows: list[StockReservation]) -> str:
        found = {_WAITS[x.status] for x in rows if x.status in _WAITS}
        return "" if demand.cancelled else ", ".join(sorted(found))

    return _column(db, scope.tenant_id, ids, said)


def held_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    return _column(db, scope.tenant_id, ids, lambda d, rows: held(rows))


def _returned(db: Session, tenant_id: UUID, line_id: UUID) -> Decimal:
    """What came back of the issues made for this line."""
    issued = [
        str(x)
        for x in db.scalars(
            select(StockDocumentLine.id)
            .join(StockDocument, StockDocument.id == StockDocumentLine.document)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.caused_by_kind == CAUSE,
                StockDocument.status == DocumentStatus.BOOKED,
                StockDocumentLine.cause_line == str(line_id),
            )
        )
    ]
    found = db.scalar(
        select(func.sum(StockDocumentLine.quantity))
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocument.tenant_id == tenant_id,
            StockDocument.caused_by_kind == "material_return",
            StockDocument.status == DocumentStatus.BOOKED,
            StockDocumentLine.cause_line.in_(issued),
        )
    )
    return Decimal(found or 0)


def to_return_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    """What was handed out for something since cancelled and is not back."""
    return _column(
        db,
        scope.tenant_id,
        ids,
        lambda d, rows: (
            max(
                handed_out(db, scope.tenant_id, d, rows)
                - _returned(db, scope.tenant_id, d.line_id),
                Decimal(0),
            )
            if d.cancelled
            else Decimal(0)
        ),
    )


def delivered_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    return _column(
        db,
        scope.tenant_id,
        ids,
        lambda d, rows: handed_out(db, scope.tenant_id, d, rows),
    )


def short_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    return _column(
        db,
        scope.tenant_id,
        ids,
        lambda d, rows: (
            Decimal(0)
            if d.cancelled
            else max(
                d.quantity - handed_out(db, scope.tenant_id, d, rows) - held(rows),
                Decimal(0),
            )
        ),
    )


def _sold_item(db: Session, tenant_id: UUID, code: str) -> Item | None:
    """An item a new sale may name: still used and kept in stock."""
    item = db.scalar(select(Item).where(Item.tenant_id == tenant_id, Item.sku == code))
    if item is None or not item.is_active or item.item_type not in STOCKED:
        return None
    return item


class LineWork:
    """What the sales order asks about a line."""

    def staff_goods(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        """Named and coded only: who may quote learns no cost, quantity or
        store from this."""
        rows = db.execute(
            select(Item.sku, Item.name)
            .where(
                Item.tenant_id == tenant_id,
                Item.is_active.is_(True),
                Item.item_type.in_(STOCKED),
            )
            .order_by(Item.name, Item.sku)
        )
        return [(sku, f"{name} ({sku})") for sku, name in rows]

    def goods_name(self, db: Session, tenant_id: UUID, reference: str) -> str | None:
        item = _sold_item(db, tenant_id, reference)
        return None if item is None else item.name

    def started(self, db: Session, tenant_id: UUID, line_id: UUID) -> bool:
        """Something handed out, or a delivery prepared. A reservation alone is
        let go again when the line is cancelled."""
        rows = reservations(db, tenant_id, line_id)
        demand = _demand(db, tenant_id, line_id)
        had = (
            delivered(rows)
            if demand is None
            else handed_out(db, tenant_id, demand, rows)
        )
        if had > 0:
            return True
        prepared = db.scalar(
            select(StockDocument.id)
            .join(StockDocumentLine, StockDocumentLine.document == StockDocument.id)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.caused_by_kind == CAUSE,
                StockDocument.status.in_((DocumentStatus.DRAFT, DocumentStatus.BOOKED)),
                StockDocumentLine.cause_line == str(line_id),
            )
            .limit(1)
        )
        return prepared is not None

    def state(self, db: Session, tenant_id: UUID, line_id: UUID) -> str:
        demand = _demand(db, tenant_id, line_id)
        if demand is None or demand.cancelled:
            return ""
        rows = reservations(db, tenant_id, line_id)
        done = handed_out(db, tenant_id, demand, rows)
        return "done" if done >= demand.quantity else "open"

    def delivery(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str | None
    ) -> str:
        """Kept goods are handed over from the store."""
        item = _item(db, tenant_id, catalogue_ref or "")
        return "delivers" if item is not None and item.item_type in STOCKED else ""

    def bills_itself(
        self, db: Session, tenant_id: UUID, line_kind: str, catalogue_ref: str
    ) -> bool:
        return False  # the order's invoice charges goods


__all__ = [
    "LineWork",
    "bind_seller",
    "delivered_column",
    "free_cancelled",
    "free_cancelled_line",
    "held_column",
    "prepare_delivery",
    "release_action",
    "reserve_job",
    "short_column",
    "take_sold",
    "to_return_column",
]
