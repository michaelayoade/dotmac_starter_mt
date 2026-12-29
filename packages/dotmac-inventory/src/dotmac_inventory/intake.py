"""The stock side of another module's record that brings goods in.

That module says what it needs as a protocol and the application hands it
``STOCK_INTAKE``; neither imports the other. The movement is made as a draft in
the caller's save and booked by the same road as any other, together with the
record's own action.

A movement a record makes is made on that record (D-1338): its own right is
asked and Stock's is not. The three copies below also run on the ground the
record's module checks, and only this file and ``price`` hand them out.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID, uuid4

from dotmac_kernel.commands import (
    DONE,
    Answer,
    Call,
    Command,
    Ground,
    Key,
    Locked,
    LockOrderError,
    lock_together,
    run_command,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.accounts import groups_of
from dotmac_inventory.actions import (
    DIFFERENCE,
    STOCK_ACTIONS,
    book_difference,
    undoing,
)
from dotmac_inventory.contracts import DocumentKind, DocumentStatus
from dotmac_inventory.models import (
    Item,
    Serial,
    StockDemand,
    StockDocument,
    StockDocumentLine,
)
from dotmac_inventory.service import InventoryError


class IntakeLine(Protocol):
    """Read only: whoever brings goods in may hand over a line that is fixed."""

    @property
    def item_id(self) -> UUID: ...

    @property
    def quantity(self) -> Decimal: ...

    @property
    def unit_cost(self) -> Decimal: ...

    @property
    def currency(self) -> str: ...

    @property
    def lot_code(self) -> str | None: ...

    @property
    def serial_numbers(self) -> str | None: ...

    @property
    def cause_line(self) -> UUID: ...

    @property
    def intake_account(self) -> UUID | None: ...


#: The grounds a record's module declares (``command_grounds``) and checks: the
#: document pressed, its own cause, the step this press needs. The stock steps
#: keep their right; only these copies also run on a ground.
_GROUNDS = (
    "procurement.document",
    "payables.document",
    "work_orders.visit_approved",
    "work_orders.approval_taken_back",
)


def _cause_of(locked: Locked, value: Act) -> str:
    """Which record made the movement: what the ground must be about."""
    row = next(r for r in locked.all(StockDocument) if r.id == value.record_id)
    return f"{row.caused_by_kind}:{row.caused_by}"


# One set for every ground: the start's list keeps one entry per command name.
RECORD_BOOK = replace(STOCK_ACTIONS["book"], grounds=_GROUNDS, ground_content=_cause_of)
RECORD_REVERSE = replace(
    STOCK_ACTIONS["reverse"], grounds=_GROUNDS, ground_content=_cause_of
)
RECORD_DIFFERENCE = replace(DIFFERENCE, grounds=_GROUNDS, ground_content=_cause_of)

#: ``commands -> the ground``, proven by the record's module while it is open.
Proof = Callable[[frozenset[str]], AbstractContextManager[Ground]]


class _NothingDone(Exception):
    def __init__(self, answer: Answer) -> None:
        self.answer = answer


def with_record(
    ctx: ListContext,
    own: Call,
    stock: Callable[[], tuple[Command, Act]],
    *,
    key: Key,
    proof: Proof,
    between: Sequence[Call] = (),
    after: Callable[[Ground], None] | None = None,
) -> Answer:
    """One press of a record that moves stock, in one save: the draft movement
    (``stock``), every lock, the record's own command under its own right,
    ``between``, then the stock on the record's ground and ``after``.

    A record's command that did nothing now leaves no draft behind; a command
    of ``between`` that did not leave its record where it leads, or a stock
    command that does nothing, refuses the press.
    """
    try:
        with conflict_savepoint(ctx.db):
            command, act = stock()
            calls = [own, *between, Call(command, act, key)]
            lock_together(ctx, [(c.command, c.value, c.key) for c in calls])
            answer = run_command(ctx, own.command, own.value, own.key, then=own.then)
            if answer.outcome != DONE:
                raise _NothingDone(answer)
            for c in between:
                said = run_command(ctx, c.command, c.value, c.key, then=c.then)
                # done now, or before with the record still where this leads
                end = None if c.command.move is None else c.command.move.end
                if said.outcome != DONE and (end is None or said.state != end):
                    raise ConflictError(
                        "The records changed. Try again.", code="record_changed"
                    )
            names = {command.name}
            if command.name == RECORD_REVERSE.name:
                names.add(RECORD_DIFFERENCE.name)
            with proof(frozenset(names)) as ground:
                moved = run_command(ctx, command, act, key, ground=ground)
                if moved.outcome != DONE:
                    raise ConflictError("The stock was not booked.", code="blocked")
                if after is not None:
                    after(ground)
    except _NothingDone as nothing:
        return nothing.answer
    except LockOrderError:
        # a row that appeared after the locks: nothing is half saved
        raise ConflictError(
            "The records changed. Try again.", code="record_changed"
        ) from None
    return answer


class _StockIntake:
    with_record = staticmethod(with_record)

    def prepare(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        number: str,
        warehouse_id: UUID,
        day: date,
        cause_kind: str,
        cause_id: UUID,
        lines: Sequence[IntakeLine],
        out: bool = False,
    ) -> tuple[Command, Act]:
        """A draft receipt, or with ``out`` a draft issue, made by the causing
        record and booked together with its action."""
        document = StockDocument(
            id=uuid4(),
            tenant_id=tenant_id,
            number=number,
            movement=DocumentKind.ISSUE if out else DocumentKind.RECEIPT,
            happened_on=day,
            from_warehouse=warehouse_id if out else None,
            to_warehouse=None if out else warehouse_id,
            caused_by_kind=cause_kind,
            caused_by=str(cause_id),
            status=DocumentStatus.DRAFT,
        )
        db.add(document)
        db.flush()
        db.add_all(
            StockDocumentLine(
                tenant_id=tenant_id,
                document=document.id,
                line=number_,
                item=line.item_id,
                quantity=line.quantity,
                # going back to the supplier: what its credit will take off
                unit_cost=line.unit_cost,
                currency_code=line.currency,
                lot_code=line.lot_code,
                serial_numbers=line.serial_numbers,
                cause_line=str(line.cause_line),
                intake_account=line.intake_account,
            )
            for number_, line in enumerate(lines, start=1)
        )
        db.flush()
        return RECORD_BOOK, Act(document.id)

    def prepare_reversal(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        cause_kind: str,
        cause_id: UUID,
        day: date,
        reason: str,
    ) -> tuple[Command, Act] | None:
        found = db.scalar(
            select(StockDocument.id).where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.caused_by_kind == cause_kind,
                StockDocument.caused_by == str(cause_id),
                StockDocument.status == DocumentStatus.BOOKED,
            )
        )
        if found is None:
            raise InventoryError("The stock movement of this record was not found.")
        return RECORD_REVERSE, Act(found, reason=reason, day=day)

    def undoing(self, cause_kind: str, cause_id: UUID) -> Any:
        return undoing(cause_kind, cause_id)

    def after_reversal(
        self,
        ctx: ListContext,
        document_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date,
        ground: Ground,
    ) -> None:
        book_difference(
            ctx,
            document_id,
            key=key,
            reason=reason,
            day=day,
            command=RECORD_DIFFERENCE,
            ground=ground,
        )

    def unit_of(self, db: Session, tenant_id: UUID, item_id: UUID) -> str | None:
        """The unit the item counts in; None: there is no such item."""
        return db.scalar(
            select(Item.base_uom).where(Item.tenant_id == tenant_id, Item.id == item_id)
        )

    def category_chain(
        self, db: Session, tenant_id: UUID, item_id: UUID
    ) -> tuple[UUID, ...]:
        """The item's category and those it belongs to, nearest first."""
        category_id = db.scalar(
            select(Item.category_id).where(
                Item.tenant_id == tenant_id, Item.id == item_id
            )
        )
        return tuple(x.id for x in groups_of(db, tenant_id, category_id))

    def serial_number(
        self,
        db: Session,
        tenant_id: UUID,
        serial_id: UUID,
        *,
        item_id: UUID,
        warehouse_id: UUID,
    ) -> str | None:
        """The piece's number, where it is of that item and in that warehouse."""
        return db.scalar(
            select(Serial.serial_number).where(
                Serial.tenant_id == tenant_id,
                Serial.id == serial_id,
                Serial.item_id == item_id,
                Serial.warehouse_id == warehouse_id,
            )
        )


class UseLine(Protocol):
    id: UUID
    item_id: str
    quantity: Decimal
    lot_code: str | None
    serial_numbers: str | None


def _line_of(
    db: Session,
    tenant_id: UUID,
    item: UUID,
    sold_line: UUID | None,
    sold_order: UUID | None,
) -> UUID | None:
    """Which sold line one item used counts for."""
    from dotmac_inventory import sold  # reads the manifest, which reads this

    if sold_line is None:
        return None
    wanted = list(
        db.scalars(
            select(StockDemand).where(
                StockDemand.tenant_id == tenant_id, StockDemand.line_id == sold_line
            )
        )
    )
    if any(one.item == item for one in wanted):
        return sold_line
    order = sold_order or next((one.order_id for one in wanted), None)
    if order is None:
        return sold_line
    open_ = [
        one
        for one in db.scalars(
            select(StockDemand).where(
                StockDemand.tenant_id == tenant_id,
                StockDemand.order_id == order,
                StockDemand.item == item,
                StockDemand.cancelled.is_(False),
            )
        )
        if sold.handed_out(
            db, tenant_id, one, sold.reservations(db, tenant_id, one.line_id)
        )
        < one.quantity
    ]
    if len(open_) > 1:
        raise InventoryError(
            "Two lines of the order are open for this item. Hand it out from the "
            "order's own line, and leave it off the visit's material."
        )
    return open_[0].line_id if open_ else sold_line


class _StockUse:
    """The stock side of a record that uses goods up: an issue, made as a draft
    in the caller's save and booked together with the record's own action."""

    with_record = staticmethod(with_record)

    def prepare(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        number: str,
        warehouse_id: UUID,
        day: date,
        cause_kind: str,
        cause_id: UUID,
        lines: Sequence[UseLine],
        project_id: UUID | None = None,
        sold_line: UUID | None = None,
        sold_order: UUID | None = None,
    ) -> tuple[Command, Act]:
        """``sold_line``: the line somebody sold that these goods are for.
        Where that line is not for an item used (the plan's line of an order
        for a plan and a router), the order's open line for the item is meant."""
        document = StockDocument(
            id=uuid4(),
            tenant_id=tenant_id,
            number=number,
            movement=DocumentKind.ISSUE,
            happened_on=day,
            from_warehouse=warehouse_id,
            caused_by_kind=cause_kind,
            caused_by=str(cause_id),
            project_id=project_id,
            status=DocumentStatus.DRAFT,
        )
        db.add(document)
        db.flush()
        db.add_all(
            StockDocumentLine(
                tenant_id=tenant_id,
                document=document.id,
                line=number_,
                item=UUID(str(line.item_id)),
                quantity=line.quantity,
                lot_code=line.lot_code,
                serial_numbers=line.serial_numbers,
                cause_line=str(line.id),
                sold_line=_line_of(
                    db, tenant_id, UUID(str(line.item_id)), sold_line, sold_order
                ),
            )
            for number_, line in enumerate(lines, start=1)
        )
        db.flush()
        return RECORD_BOOK, Act(document.id)

    def prepare_reversal(self, db: Session, **asked: Any) -> tuple[Command, Act] | None:
        return _StockIntake().prepare_reversal(db, **asked)

    def undoing(self, cause_kind: str, cause_id: UUID) -> Any:
        return undoing(cause_kind, cause_id)

    def after_reversal(self, ctx: ListContext, document_id: UUID, **said: Any) -> None:
        _StockIntake().after_reversal(ctx, document_id, **said)


STOCK_INTAKE = _StockIntake()
STOCK_USE = _StockUse()

__all__ = ["STOCK_INTAKE", "STOCK_USE", "IntakeLine", "UseLine"]
