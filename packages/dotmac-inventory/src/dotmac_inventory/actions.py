"""Book, cancel and reverse a stock movement, each one command on the road.

Carry them out with ``record_actions.carry_out``. The road locks the document and
its lines, then in one order the items, warehouses, lots, serials, balances,
reservations and movements named here; two movements of one item wait for each
other, so the last piece is taken once.

Booking is part of the same save: a closed month or a missing account refuses the
whole movement.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import Booking, Entry, LedgerRefusal, Line
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Command,
    Equality,
    Ground,
    Key,
    Locked,
    Move,
    run_command,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, object_session

from dotmac_inventory import posting
from dotmac_inventory.accounts import applied
from dotmac_inventory.contracts import (
    RETURN_CAUSES,
    DocumentKind,
    DocumentStatus,
    SerialStatus,
)
from dotmac_inventory.manifest import module
from dotmac_inventory.models import (
    Item,
    Lot,
    LotBalance,
    MovementSerial,
    ReturnCondition,
    Serial,
    StockBalance,
    StockDocument,
    StockDocumentLine,
    StockMovement,
    StockPostingAccounts,
    StockReservation,
    Warehouse,
)
from dotmac_inventory.settings import (
    COUNT_APPROVAL,
    COUNT_APPROVAL_ABOVE,
    COUNT_SECOND_PERSON,
)

#: The causing record that is being undone right now, by its own module.
_undoing: ContextVar[tuple[str, str] | None] = ContextVar(
    "dotmac_inventory_undoing", default=None
)


@contextmanager
def undoing(cause_kind: str, cause_id: UUID) -> Any:
    """A movement a record made is reversed from that record only."""
    token = _undoing.set((cause_kind, str(cause_id)))
    try:
        yield
    finally:
        _undoing.reset(token)


_WRITES = (
    StockDocument,
    StockDocumentLine,
    Lot,
    Serial,
    StockBalance,
    StockReservation,
    LotBalance,
    StockMovement,
    MovementSerial,
)


def _also(
    db: Session, tenant_id: UUID, document_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    document = db.scalar(
        select(StockDocument).where(
            StockDocument.tenant_id == tenant_id, StockDocument.id == document_id
        )
    )
    if document is None:
        return {}
    lines = db.scalars(
        select(StockDocumentLine).where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.document == document_id,
        )
    ).all()
    items = {line.item for line in lines}
    places = {w for w in (document.from_warehouse, document.to_warehouse) if w}

    def ids(model: Any, *where: Any) -> list[UUID]:
        return list(
            db.scalars(select(model.id).where(model.tenant_id == tenant_id, *where))
        )

    lots = ids(Lot, Lot.item_id.in_(items))
    numbers = [n for line in lines for n in posting.serials_named(line)]
    pieces = {line.serial for line in lines if line.serial}
    numbers += db.scalars(
        select(Serial.serial_number).where(
            Serial.tenant_id == tenant_id, Serial.id.in_(pieces)
        )
    ).all()
    reservations = [UUID(line.reservation) for line in lines if line.reservation]
    # Goods used for a sold line let go of its holds, wherever they are.
    let_go: list[UUID] = []
    if sold := {line.sold_line for line in lines if line.sold_line}:
        for hold in db.scalars(
            select(StockReservation).where(
                StockReservation.tenant_id == tenant_id,
                StockReservation.item_id.in_(items),
                StockReservation.status.in_(posting._HOLDS),
                or_(
                    *(
                        StockReservation.reservation_ref.startswith(f"{one}:")
                        for one in sold
                    )
                ),
            )
        ):
            let_go.append(hold.id)
            places.add(hold.warehouse_id)
    # A count compares every number recorded in the warehouse, scanned or not.
    counted = []
    if document.movement == DocumentKind.COUNT:
        counted = db.scalars(
            select(Serial.id).where(
                Serial.tenant_id == tenant_id,
                Serial.item_id.in_(items),
                Serial.warehouse_id == document.from_warehouse,
            )
        ).all()
    if document.movement == DocumentKind.PRICE:
        # wherever the pieces are now
        places = sorted(
            {
                *places,
                *db.scalars(
                    select(StockBalance.warehouse_id).where(
                        StockBalance.tenant_id == tenant_id,
                        StockBalance.item_id.in_(items),
                    )
                ),
            }
        )
    return {
        Item: items,
        Warehouse: places,
        Lot: lots,
        ReturnCondition: ids(ReturnCondition),
        Serial: sorted(
            {
                *ids(
                    Serial,
                    Serial.item_id.in_(items),
                    func.upper(func.trim(Serial.serial_number)).in_(
                        [normalize_serial(x) for x in numbers]
                    ),
                ),
                *counted,
                # held pieces are not free; booking has to see them
                *ids(
                    Serial,
                    Serial.item_id.in_(items),
                    Serial.status == SerialStatus.QUARANTINED.value,
                ),
            }
        ),
        StockBalance: ids(
            StockBalance,
            StockBalance.item_id.in_(items),
            StockBalance.warehouse_id.in_(places),
        ),
        # a count may find less than is held: those holds are locked too
        StockReservation: sorted(
            {
                *reservations,
                *let_go,
                *(
                    ids(
                        StockReservation,
                        StockReservation.item_id.in_(items),
                        StockReservation.warehouse_id == document.from_warehouse,
                        StockReservation.status.in_(posting._HOLDS),
                    )
                    if document.movement == DocumentKind.COUNT
                    else ()
                ),
            }
        ),
        LotBalance: ids(
            LotBalance,
            LotBalance.lot_id.in_(lots),
            LotBalance.warehouse_id.in_(places),
        ),
        # For a count, what moved since; for a reversal, what this one made.
        StockMovement: ids(
            StockMovement,
            StockMovement.item_id.in_(items),
            StockMovement.warehouse_id.in_(places),
        )
        if DocumentKind(document.movement) == DocumentKind.COUNT
        else ids(
            StockMovement,
            StockMovement.source_ref.startswith(f"stock_movement:{document_id}:"),
        ),
        StockPostingAccounts: ids(StockPostingAccounts),
    }


def _account(value: str | None, what: str) -> UUID:
    try:
        return UUID(value or "")
    except ValueError:
        raise LedgerRefusal(f"Set the {what} account for stock.") from None


def _cost_account(db: Session, item: Item, accounts: StockPostingAccounts) -> UUID:
    return _account(applied(db, item, "cost_account", accounts).account, "cost")


def _entry(locked: Locked, value: Any, document: StockDocument) -> Entry | None:
    lines = posting.lines_of(locked, document)
    accounts = locked.one(StockPostingAccounts)
    to_supplier = document.caused_by_kind == "supplier_return"
    if not any(
        line.booked_value or line.difference or (to_supplier and line.unit_cost)
        for line in lines
    ):
        return None
    if accounts is None:
        raise LedgerRefusal(
            "Say where stock is booked, or that it is not booked, first."
        )
    if not accounts.books:
        return None
    items = {row.id: row for row in locked.all(Item)}
    db = object_session(document)
    assert db is not None
    movement = DocumentKind(document.movement)
    net: dict[UUID, Decimal] = {}

    def add(account: UUID, amount: Decimal) -> None:
        net[account] = net.get(account, Decimal(0)) + amount

    for line in lines:
        item = items[line.item]
        booked = Decimal(line.booked_value or 0)
        difference = posting.two_places(Decimal(line.difference or 0))
        stock = _account(applied(db, item, "stock_account", accounts).account, "stock")
        add(stock, booked)
        # "received, not billed" of this line: the delivery's own, else today's
        received = str(line.intake_account or accounts.intake_account or "") or None
        if movement == DocumentKind.TRANSFER:
            counter = None
        elif movement == DocumentKind.PRICE:
            counter = _account(received, "received, not billed")
        elif (
            movement == DocumentKind.RECEIPT
            and document.caused_by_kind in RETURN_CAUSES
        ):
            # what comes back from use takes the cost away again
            counter = _cost_account(db, item, accounts)
        elif movement == DocumentKind.RECEIPT:
            counter = _account(received, "received, not billed")
        elif (
            movement == DocumentKind.ISSUE
            and document.caused_by_kind == "supplier_return"
        ):
            # what goes back to the supplier was never a cost
            counter = _account(received, "received, not billed")
        elif movement == DocumentKind.ISSUE:
            counter = _cost_account(db, item, accounts)
        else:
            counter = _account(
                applied(db, item, "adjustment_account", accounts).account,
                "count and correction",
            )
        if (
            movement == DocumentKind.ISSUE
            and document.caused_by_kind == "supplier_return"
            and line.unit_cost is not None
        ):
            # "received, not billed" gets what the supplier's credit takes off;
            # what stock held it at beyond that is price difference
            credited = posting.two_places(
                Decimal(line.unit_cost) * Decimal(line.quantity)
            )
            add(counter, credited)
            other, amount = "difference", -booked - credited
        elif counter is None:
            other, amount = "difference", -booked
        else:
            add(counter, -(booked + difference))
            other, amount = "difference", difference
        if amount:
            add(_account(accounts.difference_account, other), amount)
    found = tuple(
        Line(account, debit=amount) if amount > 0 else Line(account, credit=-amount)
        for account, amount in net.items()
        if amount
    )
    if not found:
        return None
    currency = items[lines[0].item].currency_code
    return Entry(day=document.happened_on, currency=currency, lines=found)


def _caused(locked: Locked, document: StockDocument) -> str | None:
    if not document.caused_by:
        return None
    if _undoing.get() == (document.caused_by_kind, document.caused_by):
        return None
    return f"Reverse the {document.caused_by_kind} that made this movement."


#: The balance is a stored copy of the movements' sum; the kit asks both.
_SUM_EQUALS = Equality(
    name="quantity_is_the_sum_of_movements",
    sql=(
        "SELECT b.id FROM mod_inventory.stock_balances b WHERE b.quantity_on_hand <> "
        "(SELECT COALESCE(SUM(m.quantity_delta), 0) "
        "FROM mod_inventory.stock_movements m "
        "WHERE m.tenant_id = b.tenant_id AND m.item_id = b.item_id "
        "AND m.warehouse_id = b.warehouse_id)"
    ),
)


def _digest(place: UUID | str | None, lines: Iterable[Any]) -> str:
    """What was counted, as written: the approval holds exactly this."""
    said = sorted(
        "|".join(
            (
                str(x.item),
                f"{Decimal(x.quantity).normalize():f}",
                str(x.lot or ""),
                x.lot_code or "",
                str(x.serial or ""),
                x.serial_numbers or "",
                "" if x.unit_cost is None else f"{Decimal(x.unit_cost).normalize():f}",
            )
        )
        for x in lines
    )
    return hashlib.sha256("\n".join((str(place), *said)).encode()).hexdigest()


def _not_second(document: StockDocument, person: object) -> str | None:
    """Why this person is no second person for the count, or nothing."""
    counted = (document.counted_by or "").split()
    if not counted:
        return "Who counted this is not recorded: make the count again."
    if person is None or str(person) in counted:
        return "Somebody other than who counted approves the count."
    return None


def _approve(
    locked: Locked, document: StockDocument, act: Act, now: datetime
) -> list[Any]:
    if document.movement != DocumentKind.COUNT:
        raise posting.InventoryError("Only a count is approved.")
    lines = posting.lines_of(locked, document)
    if not lines:
        raise posting.InventoryError("Enter what was counted.")
    db = object_session(document)
    assert db is not None
    if resolve(db, COUNT_SECOND_PERSON, tenant_id=document.tenant_id):
        why = _not_second(document, locked.actor_id)
        if why:
            raise posting.InventoryError(why)
    document.approved_on = company_day(
        object_session(document), document.tenant_id, now
    )
    document.approved_by_ref = None if locked.actor_id is None else str(locked.actor_id)
    document.approved_digest = _digest(document.from_warehouse, lines)
    return []


def confirmed_as(document: Any, lines: Iterable[Any]) -> str:
    """What a confirmation holds: where from and what, and for a transfer where
    to as well."""
    place = document.from_warehouse
    if document.movement == DocumentKind.TRANSFER:
        place = f"{place}>{document.to_warehouse}"
    return _digest(place, lines)


def _unconfirmable(locked: Locked, document: StockDocument) -> str | None:
    # "material_request" is what `requests` writes as the cause
    if (
        document.movement not in (DocumentKind.ISSUE, DocumentKind.TRANSFER)
        or document.caused_by_kind != "material_request"
    ):
        return "Only the prepared issue of a material request is confirmed."
    return None


def _confirm(
    locked: Locked, document: StockDocument, act: Act, now: datetime
) -> list[Any]:
    """A person's word that this draft, as it stands, may be booked by itself."""
    document.refused_why = None  # tried again, so an old reason no longer holds
    document.approved_on = company_day(
        object_session(document), document.tenant_id, now
    )
    document.approved_by_ref = str(locked.actor_id)
    document.approved_digest = confirmed_as(
        document, posting.lines_of(locked, document)
    )
    return []


def _lines(db: Session, tenant_id: UUID, document_id: UUID) -> list[Any]:
    return list(
        db.scalars(
            select(StockDocumentLine).where(
                StockDocumentLine.tenant_id == tenant_id,
                StockDocumentLine.document == document_id,
            )
        )
    )


def booked(ctx: ListContext, act: Act, key: Key) -> Answer:
    """The booking command; a count whose difference is large is undone again
    unless this very count was approved."""
    record_id = act.record_id
    document = ctx.db.get(StockDocument, record_id)
    a_count = (
        document is not None
        and document.tenant_id == ctx.tenant_id
        and document.movement == DocumentKind.COUNT
        and document.status == DocumentStatus.DRAFT
    )
    second = a_count and bool(
        resolve(ctx.db, COUNT_SECOND_PERSON, tenant_id=ctx.tenant_id)
    )
    held = second or (
        a_count and bool(resolve(ctx.db, COUNT_APPROVAL, tenant_id=ctx.tenant_id))
    )
    if not held:
        return run_command(ctx, STOCK_ACTIONS["book"], act, key)
    assert document is not None
    approved = document.approved_digest == _digest(
        document.from_warehouse, _lines(ctx.db, ctx.tenant_id, record_id)
    )
    # asked before booking: booking itself writes on the lines
    if second and _not_second(document, document.approved_by_ref):
        approved = False
    above = Decimal(resolve(ctx.db, COUNT_APPROVAL_ABOVE, tenant_id=ctx.tenant_id))
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, STOCK_ACTIONS["book"], act, key)
        if answer.outcome == DONE and not approved:
            found = sum(
                (
                    abs(Decimal(x.value or 0))
                    for x in _lines(ctx.db, ctx.tenant_id, record_id)
                ),
                Decimal(0),
            )
            if found > above:
                # the difference is at cost: said only to who may see costs
                said = (
                    f"by {found:,.2f}" if ctx.can("inventory.cost.read") else "too much"
                )
                raise posting.InventoryError(
                    f"The count differs {said}: approve it first."
                )
    return answer


STOCK_ACTIONS = actions_of(
    StockDocument,
    module=module,
    steps={
        "approve": Step(also=_also, rule=_approve),
        "confirm": Step(also=_also, rule=_confirm, blocked=_unconfirmable),
        "book": Step(
            writes=_WRITES[1:],
            also=_also,
            rule=posting.book,
            booking=Booking(kind="stock_movement", entry=_entry),
            equalities=(_SUM_EQUALS,),
        ),
        "cancel": Step(),
        "reverse": Step(
            writes=_WRITES[1:],
            also=_also,
            rule=posting.reverse,
            blocked=_caused,
            equalities=(_SUM_EQUALS,),
        ),
    },
)


def _remainders(locked: Locked, value: Any, document: StockDocument) -> Entry | None:
    """What a reversal moved between the stock and the difference account."""
    accounts = locked.one(StockPostingAccounts)
    if accounts is None or not accounts.books:
        return None
    items = {row.id: row for row in locked.all(Item)}
    db = object_session(document)
    assert db is not None
    net: dict[UUID, Decimal] = {}
    for line in posting.lines_of(locked, document):
        amount = posting.two_places(Decimal(line.remainder or 0))
        if not amount:
            continue
        item = items[line.item]
        stock = _account(applied(db, item, "stock_account", accounts).account, "stock")
        other = _account(accounts.difference_account, "difference")
        net[stock] = net.get(stock, Decimal(0)) - amount
        net[other] = net.get(other, Decimal(0)) + amount
    found = tuple(
        Line(account, debit=amount) if amount > 0 else Line(account, credit=-amount)
        for account, amount in net.items()
        if amount
    )
    if not found:
        return None
    currency = items[posting.lines_of(locked, document)[0].item].currency_code
    day = value.day or document.happened_on
    return Entry(day=day, currency=currency, lines=found)


_DIFFERENCE_NAME = "inventory.stock_movement.difference"
_REVERSED = DocumentStatus.REVERSED.value

DIFFERENCE = Command(
    name=_DIFFERENCE_NAME,
    module=module,
    permission="inventory.stock_movement.reverse",
    action=_DIFFERENCE_NAME,
    record=StockDocument,
    find=lambda db, tenant_id, value: {
        **_also(db, tenant_id, value.record_id),
        StockDocument: [value.record_id],
    },
    rule=lambda locked, value, now: [],
    writes=(StockDocument,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda value: value.record_id,
        end=None,
        from_states=(_REVERSED,),
        refusals={},
        column="status",
    ),
    booking=Booking(kind="stock_difference", entry=_remainders),
    person_only=True,
)


def book_difference(
    ctx: ListContext,
    document_id: UUID,
    *,
    key: Key,
    reason: str,
    day: date | None,
    command: Command | None = None,
    ground: Ground | None = None,
) -> None:
    """After a reversal, in the same save: book what could not stay on the stock."""
    left = select(StockDocumentLine.id).where(
        StockDocumentLine.tenant_id == ctx.tenant_id,
        StockDocumentLine.document == document_id,
        StockDocumentLine.remainder.is_not(None),
        StockDocumentLine.remainder != 0,
    )
    accounts = ctx.db.scalar(
        select(StockPostingAccounts).where(
            StockPostingAccounts.tenant_id == ctx.tenant_id
        )
    )
    if accounts is None or not accounts.books or not ctx.db.scalar(left.limit(1)):
        return
    act = Act(document_id, reason=reason, day=day)
    key = Key(key.kind, f"{key.value}:difference")
    run_command(ctx, command or DIFFERENCE, act, key, ground=ground)


def _nothing_after(ctx: ListContext, document_id: UUID, key: Key) -> None:
    """A sent transfer of which something arrived or was lost stays: reverse
    that first. Its draft arrival or loss goes with it."""
    from dotmac_inventory.transit import answered, answering

    lines = list(
        ctx.db.scalars(
            select(StockDocumentLine.id)
            .where(
                StockDocumentLine.tenant_id == ctx.tenant_id,
                StockDocumentLine.document == document_id,
            )
            .with_for_update()
        )
    )
    if any(answered(ctx.db, ctx.tenant_id, lines).values()):
        raise ConflictError("Reverse the arrival or the loss first.", code="blocked")
    for later_id, status in answering(ctx.db, ctx.tenant_id, lines):
        if status != DocumentStatus.DRAFT:
            continue
        run_command(
            ctx,
            STOCK_ACTIONS["cancel"],
            Act(later_id),
            Key(key.kind, f"{key.value}:cancel:{later_id}"),
        )


def reverse_movement(
    ctx: ListContext,
    document_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """Reverse a movement, and book any value it leaves behind: both or neither."""
    act = Act(document_id, reason=reason, day=day, values=dict(values or {}))
    with conflict_savepoint(ctx.db):
        _nothing_after(ctx, document_id, key)
        answer = run_command(ctx, STOCK_ACTIONS["reverse"], act, key)
        if answer.outcome == DONE:
            book_difference(ctx, document_id, key=key, reason=reason, day=day)
    return answer


carried_by(StockDocument, "reverse", reverse_movement)


def on_hand(
    db: Session, tenant_id: UUID, item_id: UUID, warehouse_id: UUID | None = None
) -> Decimal:
    """Always the sum of the movements."""
    where = [StockMovement.tenant_id == tenant_id, StockMovement.item_id == item_id]
    if warehouse_id is not None:
        where.append(StockMovement.warehouse_id == warehouse_id)
    found = db.scalar(select(func.sum(StockMovement.quantity_delta)).where(*where))
    return Decimal(found or 0)


__all__ = [
    "STOCK_ACTIONS",
    "book_difference",
    "on_hand",
    "reverse_movement",
    "undoing",
]
