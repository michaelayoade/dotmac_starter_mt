"""A piece that comes back from a customer, taken in by its serial number.

It goes in as a receipt that is booked in the same save, so quantity, value and
accounts follow the one road. The condition says whether it is free stock and
what it is worth.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.commands import DONE, Command, Key, Move, run_command
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.contracts import (
    REPAIRED_PIECE,
    RETURNED_PIECE,
    DocumentKind,
    SerialStatus,
    TakenBackAt,
)
from dotmac_inventory.customer_devices import pieces_out
from dotmac_inventory.manifest import module
from dotmac_inventory.models import (
    Item,
    Lot,
    MovementSerial,
    ReturnCondition,
    Serial,
    StockDocument,
    StockMovement,
)
from dotmac_inventory.requests import _draft, book_movement
from dotmac_inventory.settings import TAKE_BACK

#: What a company starts with; it changes, renames or switches them off.
_STARTING: Final = (
    ("good", "Good", True, TakenBackAt.COST),
    ("check", "To be checked", False, TakenBackAt.COST),
    ("broken", "Broken", False, TakenBackAt.NOTHING),
)


def starting_conditions(ctx: ListContext) -> None:
    """Only where the company has none at all."""
    if ctx.db.scalar(
        select(ReturnCondition.id)
        .where(ReturnCondition.tenant_id == ctx.tenant_id)
        .limit(1)
    ):
        return
    ctx.db.add_all(
        ReturnCondition(
            tenant_id=ctx.tenant_id, code=code, name=name, free=free, valued=valued
        )
        for code, name, free, valued in _STARTING
    )
    ctx.db.flush()


def _piece(ctx: ListContext, serial_id: UUID) -> Serial:
    piece = ctx.db.get(Serial, serial_id, with_for_update=True)
    if piece is None or piece.tenant_id != ctx.tenant_id:
        raise ConflictError("The serial number was not found.", code="blocked")
    return piece


def _condition(ctx: ListContext, value: object) -> ReturnCondition:
    found = ctx.db.get(ReturnCondition, UUID(str(value)))
    if found is None or found.tenant_id != ctx.tenant_id or not found.active:
        raise ConflictError("Choose a condition that is in use.", code="blocked")
    return found


def take_back(ctx: ListContext, serial_id: UUID, values: Mapping[str, Any]) -> None:
    """A piece that is out comes back. One found broken does not go into
    stock: it is known, and where it lies, without quantity or value."""
    if not resolve(ctx.db, TAKE_BACK, tenant_id=ctx.tenant_id):
        raise ConflictError("Taking used pieces back is switched off.", code="blocked")
    piece = _piece(ctx, serial_id)
    if piece.status not in (SerialStatus.ISSUED.value, SerialStatus.LOST.value):
        raise ConflictError(
            "Only a piece that is out, or was lost, can come back.", code="blocked"
        )
    condition = _condition(ctx, values.get("found"))
    if condition.valued == TakenBackAt.NOTHING:
        _outside(ctx, BROKEN, serial_id, values)
        return
    _take_in(ctx, piece, condition, values, RETURNED_PIECE)


def repaired(ctx: ListContext, serial_id: UUID, values: Mapping[str, Any]) -> None:
    """A broken piece is taken in at this moment, worth what a return is."""
    piece = _piece(ctx, serial_id)
    if piece.status not in (SerialStatus.BROKEN.value, SerialStatus.SENT_BACK.value):
        raise ConflictError(
            "Only a broken piece, or one sent back, can be repaired.", code="blocked"
        )
    condition = _condition(ctx, values.get("found"))
    if condition.valued == TakenBackAt.NOTHING:
        raise ConflictError("Choose what it is now.", code="blocked")
    _take_in(ctx, piece, condition, values, REPAIRED_PIECE)


def thrown_away(ctx: ListContext, serial_id: UUID, values: Mapping[str, Any]) -> None:
    _outside(ctx, SCRAPPED, serial_id, values)


def _outside(
    ctx: ListContext, command: Command, serial_id: UUID, values: Mapping[str, Any]
) -> None:
    act = Act(serial_id, values=dict(values))
    run_command(ctx, command, act, Key("form", f"{command.name}:{uuid4()}"))


def _take_in(
    ctx: ListContext,
    piece: Serial,
    condition: ReturnCondition,
    values: Mapping[str, Any],
    cause: str,
) -> None:
    # the last time it went out; a return undone since does not change that
    went = ctx.db.scalars(
        select(StockMovement)
        .join(MovementSerial, MovementSerial.movement_id == StockMovement.id)
        .where(
            StockMovement.tenant_id == ctx.tenant_id,
            MovementSerial.serial_id == piece.id,
            StockMovement.quantity_delta < 0,
            StockMovement.reversal_of.is_(None),
        )
        .order_by(StockMovement.created_at.desc())
        .limit(1)
    ).first()
    item = ctx.db.get(Item, piece.item_id)
    if went is None or item is None:
        raise ConflictError("How it went out is not recorded.", code="blocked")
    cost = Decimal(went.unit_cost)
    lot_code = None
    if item.track_lots:
        lot = ctx.db.get(Lot, piece.lot_id)
        lot_code = None if lot is None else lot.code
        # one lot has one cost; a piece worth something else gets its own
        if lot is None or Decimal(lot.unit_cost) != cost:
            lot_code = f"return {went.id}"
    parts = went.source_ref.split(":")
    issue = (
        ctx.db.get(StockDocument, UUID(parts[1]))
        if parts[0] == "stock_movement"
        else None
    )
    if issue is not None and issue.caused_by_kind == "supplier_return":
        # it was never a cost, so no cost may be given back
        raise ConflictError(
            "It went back to the supplier. Receive it again as a receipt, at cost "
            "0 where it replaces the one sent.",
            code="blocked",
        )
    document_id = _draft(
        ctx,
        DocumentKind.RECEIPT,
        cause,
        [
            {
                "item": item.id,
                "quantity": Decimal(1),
                "unit_cost": cost,
                "currency_code": item.currency_code,
                "lot_code": lot_code,
                "serial_numbers": piece.serial_number,
                "condition": condition.id,
            }
        ],
        project_id=None if issue is None else issue.project_id,
        to_warehouse=UUID(str(values.get("into"))),
    )
    answer = book_movement(ctx, document_id, key=Key("form", f"back:{document_id}"))
    if answer.outcome != DONE:
        raise ConflictError("The return could not be booked.", code="blocked")


def take_back_number(
    ctx: ListContext, serial_number: str, values: Mapping[str, Any]
) -> None:
    """For a screen that knows the number, not the record (a customer's device)."""
    out = pieces_out(ctx.db, ctx.tenant_id, serial_number) or pieces_out(
        ctx.db, ctx.tenant_id, serial_number, SerialStatus.LOST
    )
    if len(out) != 1:
        raise ConflictError(
            "Stock does not know one piece out under this number.", code="blocked"
        )
    take_back(ctx, out[0], values)


def lost_number(
    ctx: ListContext, serial_number: str, why: str, *, proof: Any = None
) -> None:
    """A piece that is out is not coming back. One stock does not know as out
    needs nothing here: its cost was booked when it went.

    ``proof(serial_number, command)``: the ground of the module that keeps the
    device, where its own right says it; else Stock's right is asked."""
    out = pieces_out(ctx.db, ctx.tenant_id, serial_number)
    if len(out) > 1:
        raise ConflictError(
            "Stock knows more than one piece out under this number.", code="blocked"
        )
    for piece_id in out:
        if proof is None:
            _outside(ctx, LOST, piece_id, {"why": why})
            continue
        piece = _piece(ctx, piece_id)
        act = Act(piece_id, values={"why": why})
        with proof(piece.serial_number, RECORD_LOST.name) as ground:
            key = Key("form", f"{RECORD_LOST.name}:{uuid4()}")
            run_command(ctx, RECORD_LOST, act, key, ground=ground)


def sent_back(ctx: ListContext, serial_id: UUID, values: Mapping[str, Any]) -> None:
    """A broken piece goes to the supplier under warranty. It carries no stock
    value; a replacement comes in as a receipt, a credit as a credit note."""
    _outside(ctx, SENT_BACK, serial_id, values)


def _gone(to: SerialStatus) -> Any:
    def rule(locked: Any, value: Any, now: Any) -> list[Any]:
        piece = locked.one(Serial)
        piece.status = to.value
        piece.warehouse_id = None
        return []

    return rule


def expected(db: Session, tenant_id: UUID, serial_number: str) -> str:
    """How stock waits for a piece: "out", "lost", or not at all."""
    if pieces_out(db, tenant_id, serial_number):
        return "out"
    if pieces_out(db, tenant_id, serial_number, SerialStatus.LOST):
        return "lost"
    return ""


class DeviceStock:
    """Offered to whatever keeps customers' devices, through a kernel Partner."""

    take_back = staticmethod(take_back_number)
    lost = staticmethod(lost_number)
    expects = staticmethod(expected)


def _checked(locked: Any, value: Any, now: Any) -> list[Any]:
    piece = locked.one(Serial)
    wanted = UUID(str(value.values.get("found")))
    found = [c for c in locked.all(ReturnCondition) if c.id == wanted and c.active]
    if not found:
        raise ConflictError("Choose a condition that is in use.", code="blocked")
    piece.condition = wanted
    if found[0].free:
        piece.status = SerialStatus.AVAILABLE.value
    return []


_CHECKED_NAME = "inventory.serial_number.checked"

CHECKED = Command(
    name=_CHECKED_NAME,
    module=module,
    permission="inventory.stock_movement.book",
    action=_CHECKED_NAME,
    record=Serial,
    find=lambda db, tenant_id, value: {
        Serial: [value.record_id],
        ReturnCondition: list(
            db.scalars(
                select(ReturnCondition.id).where(ReturnCondition.tenant_id == tenant_id)
            )
        ),
    },
    rule=_checked,
    writes=(Serial,),
    stamp=lambda row: (None, None),
    move=Move(
        record_id=lambda value: value.record_id,
        end=None,
        from_states=(SerialStatus.QUARANTINED.value,),
        refusals={},
        column="status",
    ),
    person_only=True,
)


def checked(ctx: ListContext, serial_id: UUID, values: Mapping[str, Any]) -> None:
    """A held piece was looked at: a free condition puts it back into stock.
    Its value stays; what is to be written off goes by a correction."""
    act = Act(serial_id, values=dict(values))
    run_command(ctx, CHECKED, act, Key("form", f"checked:{uuid4()}"))


def _leave_outside(locked: Any, value: Any, now: Any) -> list[Any]:
    piece = locked.one(Serial)
    wanted = UUID(str(value.values.get("found")))
    if not any(
        c.id == wanted and c.active and c.valued == TakenBackAt.NOTHING
        for c in locked.all(ReturnCondition)
    ):
        raise ConflictError("Choose a condition that is in use.", code="blocked")
    piece.condition = wanted
    piece.warehouse_id = UUID(str(value.values.get("into")))
    piece.status = SerialStatus.BROKEN.value
    return []


def _scrap(locked: Any, value: Any, now: Any) -> list[Any]:
    piece = locked.one(Serial)
    piece.status = SerialStatus.SCRAPPED.value
    piece.warehouse_id = None
    return []


def _piece_command(name: str, rule: Any, *was: SerialStatus) -> Command:
    """A change to a piece that is outside stock: no quantity, no value."""
    return Command(
        name=name,
        module=module,
        permission="inventory.stock_movement.book",
        action=name,
        record=Serial,
        find=_with_conditions,
        rule=rule,
        writes=(Serial,),
        stamp=lambda row: (None, None),
        move=Move(
            record_id=lambda value: value.record_id,
            end=None,
            from_states=tuple(one.value for one in was),
            refusals={},
            column="status",
        ),
        person_only=True,
    )


def _with_conditions(db: Any, tenant_id: UUID, value: Any) -> dict[type, Any]:
    return {
        Serial: [value.record_id],
        ReturnCondition: list(
            db.scalars(
                select(ReturnCondition.id).where(ReturnCondition.tenant_id == tenant_id)
            )
        ),
    }


BROKEN = _piece_command(
    "inventory.serial_number.broken",
    _leave_outside,
    SerialStatus.ISSUED,
    SerialStatus.LOST,
)
SCRAPPED = _piece_command(
    "inventory.serial_number.thrown_away", _scrap, SerialStatus.BROKEN
)
LOST = _piece_command(
    "inventory.serial_number.lost", _gone(SerialStatus.LOST), SerialStatus.ISSUED
)
#: The same step on the ground of whoever keeps customers' devices: it changes
#: the number's status only, no quantity, value or entry.
RECORD_LOST = replace(
    LOST,
    grounds=("pon_access.not_coming_back",),
    ground_content=lambda locked, value: locked.one(Serial).serial_number,
)
SENT_BACK = _piece_command(
    "inventory.serial_number.sent_back",
    _gone(SerialStatus.SENT_BACK),
    SerialStatus.BROKEN,
)


__all__ = [
    "BROKEN",
    "CHECKED",
    "LOST",
    "SCRAPPED",
    "SENT_BACK",
    "DeviceStock",
    "checked",
    "lost_number",
    "repaired",
    "sent_back",
    "starting_conditions",
    "take_back",
    "take_back_number",
    "thrown_away",
]
