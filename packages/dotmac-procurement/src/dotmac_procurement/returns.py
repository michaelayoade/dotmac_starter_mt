"""Sending goods back: part or all of a receipt. The goods leave stock and the
order waits for them again, in one save. The supplier's credit note belongs to
payables, which reads ``return_facts``."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import Booking, Entry, Line
from dotmac_kernel.commands import Answer, Call, Command, Key, Locked, run_together
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_procurement import capitalise, documents, grounds, ports
from dotmac_procurement.commitments import (
    count_goods,
    receiving_within,
    take_goods_back,
    why_not_in,
    why_not_out,
)
from dotmac_procurement.contracts import (
    ReceiptStatus,
    Refused,
    ReturnStatus,
)
from dotmac_procurement.forms import numbers_in
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    ProcurementEvidence,
    PurchaseOrder,
    PurchaseOrderLine,
    ReceiptObservationRecord,
    SupplierReturn,
    SupplierReturnLine,
)
from dotmac_procurement.receiving import accepted_of, rate_of
from dotmac_procurement.settings import RETURN_APPROVAL

_CAUSE = "supplier_return"
_SOURCE = "procurement.supplier_return"


def _lines(db: Session, tenant_id: UUID, return_id: UUID) -> list[SupplierReturnLine]:
    return list(
        db.scalars(
            select(SupplierReturnLine)
            .where(
                SupplierReturnLine.tenant_id == tenant_id,
                SupplierReturnLine.supplier_return == return_id,
            )
            .order_by(SupplierReturnLine.line)
        )
    )


def _also(
    db: Session, tenant_id: UUID, return_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    receipt_id = db.scalar(
        select(SupplierReturn.receipt).where(
            SupplierReturn.tenant_id == tenant_id, SupplierReturn.id == return_id
        )
    )
    receipt = None if receipt_id is None else db.get(GoodsReceipt, receipt_id)
    if receipt is None:
        return {}
    received = list(
        db.scalars(
            select(GoodsReceiptLine).where(
                GoodsReceiptLine.tenant_id == tenant_id,
                GoodsReceiptLine.receipt == receipt.id,
            )
        )
    )
    returns = list(
        db.scalars(
            select(SupplierReturn.id).where(
                SupplierReturn.tenant_id == tenant_id,
                SupplierReturn.receipt == receipt.id,
            )
        )
    )
    return {
        GoodsReceipt: [receipt.id],
        GoodsReceiptLine: [x.id for x in received],
        PurchaseOrder: [receipt.purchase_order],
        PurchaseOrderLine: [x.order_line for x in received],
        ProcurementEvidence: documents.evidence_ids(
            db, tenant_id, receipt.purchase_order
        ),
        SupplierReturn: [x for x in returns if x != return_id],
        SupplierReturnLine: list(
            db.scalars(
                select(SupplierReturnLine.id).where(
                    SupplierReturnLine.tenant_id == tenant_id,
                    SupplierReturnLine.supplier_return.in_(returns),
                )
            )
        ),
    }


def _going(locked: Locked, document: SupplierReturn) -> dict[UUID, Decimal]:
    """What the return's locked lines send back, by order line."""
    source = {x.id: x.order_line for x in locked.all(GoodsReceiptLine)}
    out: dict[UUID, Decimal] = {}
    for line in locked.all(SupplierReturnLine):
        if line.supplier_return == document.id:
            key = source[line.receipt_line]
            out[key] = out.get(key, Decimal(0)) + Decimal(line.returned)
    return out


def _take_out(
    locked: Locked, document: SupplierReturn, act: Act, now: datetime
) -> list[Any]:
    return take_goods_back(locked, _going(locked, document), now, document.explanation)


def _bring_back(
    locked: Locked, document: SupplierReturn, act: Act, now: datetime
) -> list[Any]:
    return count_goods(
        locked,
        _going(locked, document),
        now,
        source_owner=_SOURCE,
        source_event_id=f"{document.id}:reversed",
    )


def _prices_since(
    locked: Locked, line: PurchaseOrderLine, since: datetime
) -> set[Decimal]:
    """The line's price now, and in every version a change order replaced since
    ``since``: what comes back takes the price of the day it left."""
    found = {Decimal(line.unit_price)}
    for row in locked.all(ProcurementEvidence):
        if (
            row.event_type != "procurement.purchase_order_replaced.v1"
            or row.occurred_at < since
        ):
            continue
        for was in json.loads(row.details_json)["document"]["lines"]:
            if str(was["id"]) == str(line.id):
                found.add(Decimal(was["unit_price"]))
    return found


def _billed_dearer(locked: Locked, document: SupplierReturn) -> str | None:
    """A bill that came after the goods left, at another price: what comes back
    by cancelling would come in at the old one (D-2116)."""
    db = object_session(document)
    delivery = locked.one(GoodsReceipt)
    if db is None or delivery is None:
        return None
    ordered = {x.id: x for x in locked.all(PurchaseOrderLine)}
    for order_line, coming in _going(locked, document).items():
        line = ordered[order_line]
        # only goods are booked on "received, not billed"
        if ports.stock_item(line) is None and line.asset_category_id is None:
            continue
        if any(
            ports.held_dearer(
                db,
                document.tenant_id,
                order_line,
                document.number,
                coming,
                Decimal(line.quantity_received),
                price * rate_of(delivery),
            )
            for price in _prices_since(locked, line, document.created_at)
        ):
            return (
                "A bill now holds these goods at another price: accept them as a "
                "new delivery, which takes that price, and cancel the credit note "
                "of this return if one is drafted. If the order is closed: reverse "
                "that bill, cancel this return and book the bill again."
            )
    return None


def _coming_back(locked: Locked, document: SupplierReturn) -> str | None:
    going = _going(locked, document)
    return why_not_in(locked, going) or _billed_dearer(locked, document)


def _judge(locked: Locked, document: SupplierReturn) -> str | None:
    """Never more back than was accepted, counting what already went."""
    receipt = locked.one(GoodsReceipt)
    if receipt is None or receipt.status != ReceiptStatus.ACCEPTED:
        return "Only an accepted receipt's goods go back."
    received = {x.id: x for x in locked.all(GoodsReceiptLine)}
    sent = {x.id for x in locked.all(SupplierReturn) if x.status == ReturnStatus.SENT}
    mine = [
        x for x in locked.all(SupplierReturnLine) if x.supplier_return == document.id
    ]
    if not mine:
        return "Say what goes back."
    gone: dict[UUID, Decimal] = {}
    numbers: dict[UUID, set[str]] = {}
    for line in locked.all(SupplierReturnLine):
        if line.supplier_return in sent:
            gone[line.receipt_line] = gone.get(line.receipt_line, 0) + line.returned
            numbers.setdefault(line.receipt_line, set()).update(
                numbers_in(line.serial_numbers)
            )
    for line in mine:
        source = received.get(line.receipt_line)
        if source is None or source.receipt != receipt.id:
            return "A line belongs to another receipt."
        if Decimal(line.returned) <= 0:
            return "Say how many go back."
        gone[source.id] = gone.get(source.id, 0) + line.returned
        if gone[source.id] > accepted_of(source):
            return "More would go back than came in."
        named = numbers_in(line.serial_numbers)
        if named - numbers_in(source.serial_numbers) or named & numbers.get(
            source.id, set()
        ):
            return "Only serial numbers that came in on this line, once."
        numbers.setdefault(source.id, set()).update(named)
    return why_not_out(locked, _going(locked, document))


def _digest(lines: Iterable[Any]) -> str:
    said = sorted(
        f"{x.receipt_line}:{Decimal(x.returned).normalize():f}:{x.serial_numbers or ''}"
        for x in lines
    )
    return hashlib.sha256("|".join(said).encode()).hexdigest()


def _approve(
    locked: Locked, document: SupplierReturn, act: Act, now: datetime
) -> Sequence[Any]:
    lines = [
        x for x in locked.all(SupplierReturnLine) if x.supplier_return == document.id
    ]
    if not lines:
        raise Refused("Say what goes back.")
    document.approved_on = company_day(
        object_session(document), document.tenant_id, now
    )
    document.approved_digest = _digest(lines)
    return []


def _not_approved(db: Session, tenant_id: UUID, return_id: UUID) -> str | None:
    """Why it may not be sent yet, where returns are approved first."""
    if not resolve(db, RETURN_APPROVAL, tenant_id=tenant_id):
        return None
    found = db.get(SupplierReturn, return_id)
    if found is None or found.tenant_id != tenant_id:
        return None  # the road says it was not found
    lines = db.scalars(
        select(SupplierReturnLine).where(
            SupplierReturnLine.tenant_id == tenant_id,
            SupplierReturnLine.supplier_return == return_id,
        )
    )
    if found.approved_digest != _digest(lines):
        return "Approve it first."
    return None


def _why_not_send(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return _not_approved(ctx.db, ctx.tenant_id, record_id) or plain()


def _asset_entry(locked: Locked, value: Any, document: SupplierReturn) -> Entry | None:
    """What goes back leaves the asset account at what the register held; a
    piece it keeps no cost of leaves the expense account, where it was booked.
    "Received, not billed" gets what the supplier's credit will take off; what
    lies between is price difference."""
    order = locked.one(PurchaseOrder)
    db = object_session(document)
    if order is None or db is None:
        return None
    ordered = {x.id: x for x in locked.all(PurchaseOrderLine)}
    received = {x.id: x for x in locked.all(GoodsReceiptLine)}
    mine = [
        (x, ordered[received[x.receipt_line].order_line])
        for x in locked.all(SupplierReturnLine)
        if x.supplier_return == document.id and x.asset_pieces
    ]
    if not mine:
        return None
    delivery = db.get(GoodsReceipt, document.receipt)
    company = company_currency(db, document.tenant_id)
    each = _credit_prices(db, document.tenant_id, mine, rate_of(delivery))
    net: dict[UUID, Decimal] = {}

    def add(account: UUID, amount: Decimal) -> None:
        net[account] = net.get(account, Decimal(0)) + amount

    for line, wanted in mine:
        costs = [cost for _, cost, _ in json.loads(line.asset_pieces)]
        # a piece with no cost in the register (values off) was booked at the
        # price credited, to the expense account
        known = sum((Decimal(c) for c in costs if c is not None), Decimal(0))
        unkept = costs.count(None)
        credit = (each[wanted.id] * line.returned).quantize(
            Decimal("0.01"), rounding=DEFAULT_ROUNDING
        )
        expensed = (credit * unkept / len(costs)).quantize(
            Decimal("0.01"), rounding=DEFAULT_ROUNDING
        )
        parts = [
            (flag, amount)
            for flag, amount, wanted_one in (
                (False, known, unkept < len(costs)),
                (True, expensed, unkept > 0),
            )
            if wanted_one
        ]
        found = [
            (
                ports.asset_accounts(
                    db, document.tenant_id, wanted.asset_category_id, company, flag
                ),
                amount,
            )
            for flag, amount in parts
        ]
        if any(accounts is None for accounts, _ in found):
            continue
        register = known + expensed
        # the account the delivery was booked on, not the one set today
        add(received[line.receipt_line].intake_account or found[0][0][1], credit)
        for accounts, amount in found:
            add(accounts[0], -amount)
        if credit != register:
            other = ports.difference_account(db, document.tenant_id)
            if other is None:
                raise Refused("set the price difference account first")
            add(other, register - credit)
    lines = tuple(
        Line(account, debit=amount) if amount > 0 else Line(account, credit=-amount)
        for account, amount in net.items()
        if amount
    )
    if not lines:
        return None
    return Entry(day=document.returned_on, currency=company, lines=lines)


#: What sending and reversing also write.
_COUNTED = (
    PurchaseOrder,
    PurchaseOrderLine,
    ReceiptObservationRecord,
    ProcurementEvidence,
)

RETURN_ACTIONS = actions_of(
    SupplierReturn,
    module=module,
    steps={
        "approve": Step(also=_also, rule=_approve),
        "send": Step(
            writes=_COUNTED,
            also=_also,
            blocked=_judge,
            rule=_take_out,
            booking=Booking(kind="supplier_return", entry=_asset_entry),
            then=True,
        ),
        "cancel": Step(),
        "reverse": Step(
            writes=_COUNTED,
            also=_also,
            blocked=_coming_back,
            rule=_bring_back,
            person_only=True,
            then=True,
        ),
    },
)


def _document(ctx: ListContext, return_id: UUID) -> tuple[Any, Any, Any]:
    found = ctx.db.get(SupplierReturn, return_id)
    if found is None or found.tenant_id != ctx.tenant_id:
        raise Refused("the return was not found")
    receipt = ctx.db.get(GoodsReceipt, found.receipt)
    assert receipt is not None
    order = ctx.db.get(PurchaseOrder, receipt.purchase_order)
    assert order is not None
    return found, receipt, order


def _quantities(
    ctx: ListContext, return_id: UUID
) -> list[tuple[SupplierReturnLine, GoodsReceiptLine, PurchaseOrderLine]]:
    out = []
    for line in _lines(ctx.db, ctx.tenant_id, return_id):
        source = ctx.db.get(GoodsReceiptLine, line.receipt_line)
        assert source is not None
        ordered = ctx.db.get(PurchaseOrderLine, source.order_line)
        assert ordered is not None
        out.append((line, source, ordered))
    return out


def _credit_prices(
    db: Session, tenant_id: UUID, lines: Iterable[tuple[Any, Any]], rate: Decimal
) -> dict[UUID, Decimal]:
    """By order line, what one of the pieces going back will be credited at, in
    company money; ``rate`` is the delivery's."""
    sent: dict[UUID, Decimal] = {}
    ordered: dict[UUID, Any] = {}
    for line, order_line in lines:
        sent[order_line.id] = sent.get(order_line.id, Decimal(0)) + line.returned
        ordered[order_line.id] = order_line
    return {
        key: (
            ports.returned_worth(
                db, tenant_id, key, quantity, Decimal(ordered[key].unit_price) * rate
            )
            / quantity
        ).quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING)
        for key, quantity in sent.items()
        if quantity
    }


def _stock_lines(ctx: ListContext, return_id: UUID) -> list[ports.StockLine]:
    """What goes back, in company money."""
    delivery = _document(ctx, return_id)[1]
    unit = company_currency(ctx.db, ctx.tenant_id)
    out = []
    found = _quantities(ctx, return_id)
    each = _credit_prices(
        ctx.db, ctx.tenant_id, [(x, o) for x, _, o in found], rate_of(delivery)
    )
    for line, source, ordered in found:
        item_id = ports.stock_item(ordered)
        # goods that became assets never entered stock
        if item_id is None or ordered.asset_category_id is not None:
            continue
        out.append(
            ports.StockLine(
                item_id=item_id,
                quantity=Decimal(line.returned),
                unit_cost=each[ordered.id],
                currency=unit,
                lot_code=source.lot_code,
                serial_numbers=line.serial_numbers,
                cause_line=line.id,
                intake_account=source.intake_account,
            )
        )
    return out


def _per_order_line(ctx: ListContext, return_id: UUID) -> dict[UUID, Decimal]:
    out: dict[UUID, Decimal] = {}
    for line, source, _ in _quantities(ctx, return_id):
        held = out.get(source.order_line, Decimal(0))
        out[source.order_line] = held + Decimal(line.returned)
    return out


def _going_assets(ctx: ListContext, return_id: UUID) -> list[str]:
    """Which assets go back: those named by serial number, else the last of
    the delivery line. What each costs is kept on the return line, for the
    entry and for a return undone."""
    made_by = capitalise.maker()
    refs: list[str] = []
    chosen: set[str] = set()
    for line, source, ordered in _quantities(ctx, return_id):
        if ordered.asset_category_id is None:
            continue
        if made_by is None:
            raise Refused("assets are not installed: these cannot go back")
        start = capitalise.prefix(ordered.id)
        made = made_by.made(ctx, start)
        serials = made_by.serials(ctx, start)
        here = [
            ref
            for n in capitalise.numbers_of(source.asset_pieces)
            if (ref := f"{start}{n}") in made and ref not in chosen
        ]
        count = int(line.returned)
        if count != line.returned or count > len(here):
            raise Refused("that many assets of this delivery are not there")
        named = numbers_in(line.serial_numbers)
        mine = [r for r in here if serials.get(r) in named] if named else here[-count:]
        if len(mine) != count:
            raise Refused("name the serial number of each piece that goes back")
        for ref in mine:
            if why := made_by.why_not(ctx, ref):
                raise Refused(why)
        chosen.update(mine)
        refs.extend(mine)
        line.asset_pieces = json.dumps(
            [
                [
                    int(r.rsplit(":", 1)[1]),
                    None if made[r] is None else str(made[r]),
                    serials.get(r),
                ]
                for r in mine
            ]
        )
    ctx.db.flush()
    return refs


def _remake_assets(ctx: ListContext, return_id: UUID) -> None:
    """The return is undone: what was withdrawn for it is there again, with the
    cost it had, or without one."""
    _, receipt, order = _document(ctx, return_id)
    for line, _, ordered in _quantities(ctx, return_id):
        if not line.asset_pieces:
            continue
        made_by = capitalise.maker()
        if made_by is None:
            raise Refused("assets are not installed: these cannot come back")
        for number, cost, serial in json.loads(line.asset_pieces):
            made_by.make(
                ctx,
                ref=f"{capitalise.prefix(ordered.id)}{number}",
                name=ordered.description[:200],
                category_id=ordered.asset_category_id,
                cost=None if cost is None else Decimal(cost),
                # the kept cost is company money, whatever the order is in
                currency=company_currency(ctx.db, ctx.tenant_id),
                day=receipt.received_on,
                serial=serial,
                supplier=order.supplier_ref,
            )


def _at_order_price(
    ctx: ListContext, return_id: UUID
) -> list[tuple[UUID, Decimal, Decimal]]:
    """(order line, how many, order price) of what goes back."""
    out = []
    for order_line, quantity in _per_order_line(ctx, return_id).items():
        ordered = ctx.db.get(PurchaseOrderLine, order_line)
        assert ordered is not None
        out.append((order_line, quantity, Decimal(ordered.unit_price)))
    return out


def _book_return_rate(
    ctx: ListContext, record_id: UUID, document: Any, receipt: Any
) -> None:
    """With the status, before the credit is drafted: it judges what is still
    billed."""
    if (rated := ports.return_rate()) and receipt.rate:
        rated[0](
            ctx,
            record_id,
            document.returned_on,
            rate_of(receipt),
            _at_order_price(ctx, record_id),
        )


def _unbook_return_rate(
    ctx: ListContext, record_id: UUID, on: date, reason: str
) -> None:
    if rated := ports.return_rate():
        rated[1](ctx, record_id, on, reason)


def send_return(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    document, receipt, _ = _document(ctx, record_id)
    if document.status == ReturnStatus.DRAFT and (
        why := _not_approved(ctx.db, ctx.tenant_id, record_id)
    ):
        raise Refused(why)
    refs: list[str] = []

    def then() -> None:
        _book_return_rate(ctx, record_id, document, receipt)
        # the assets' own step runs inside this command only
        if refs:
            made_by = capitalise.maker()
            assert made_by is not None
            for ref in refs:
                made_by.withdraw(ctx, ref, f"sent back on {document.number}")

    own = Call(RETURN_ACTIONS["send"], Act(record_id), key, then)
    draft = document.status == ReturnStatus.DRAFT
    stocked = _stock_lines(ctx, record_id) if draft else []
    with conflict_savepoint(ctx.db):
        refs.extend(_going_assets(ctx, record_id) if draft else [])
        if not stocked:
            answer = run_together(ctx, [own])[0]
        else:
            stock = ports.stock()
            if stock is None:
                raise Refused("stock is not installed: these cannot go back")
            # the return's own right; the stock follows on its ground
            answer = stock.with_record(
                ctx,
                own,
                partial(
                    stock.prepare,
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    number=f"RT-{document.number}"[:40],
                    warehouse_id=receipt.warehouse_id,
                    day=document.returned_on,
                    cause_kind=_CAUSE,
                    cause_id=record_id,
                    lines=stocked,
                    out=True,
                ),
                key=Key(key.kind, f"{key.value}:stock"),
                proof=partial(grounds.pressed, record_id, _CAUSE),
            )
        if answer.outcome == "done":
            ports.credit(
                ctx,
                document.number,
                list(_per_order_line(ctx, record_id).items()),
            )
    return answer


def reverse_return(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """A return made by mistake: the goods are back in stock and counted."""
    document = _document(ctx, record_id)[0]
    if found := ports.bills_naming(ctx.db, ctx.tenant_id, record_id):
        raise Refused(f"a credit note names this return: {', '.join(found)}")
    on = day or company_day(ctx.db, ctx.tenant_id, ctx.now)
    calls: list[Call | tuple[Command, Any, Key]] = [
        Call(
            RETURN_ACTIONS["reverse"],
            Act(record_id, reason=reason),
            key,
            partial(_unbook_return_rate, ctx, record_id, on, reason),
        )
    ]
    stocked = document.status == ReturnStatus.SENT and bool(
        _stock_lines(ctx, record_id)
    )
    with conflict_savepoint(ctx.db), receiving_within(ctx):
        # the drafted credits are cancelled with it, asking nothing more
        theirs = ports.uncredit(
            ctx, document.number, RETURN_ACTIONS["reverse"].permission
        )
        credits = [
            Call(command, said, Key(key.kind, f"{key.value}:credit:{number}"))
            for number, (command, said) in enumerate(theirs)
        ]
        if not stocked:
            answer = run_together(ctx, [*calls, *credits])[0]
        else:
            stock = ports.stock()
            if stock is None:
                raise Refused("stock is not installed: it cannot come back")
            found_call = stock.prepare_reversal(
                ctx.db,
                tenant_id=ctx.tenant_id,
                cause_kind=_CAUSE,
                cause_id=record_id,
                day=on,
                reason=reason,
            )
            assert found_call is not None
            with stock.undoing(_CAUSE, record_id):
                answer = stock.with_record(
                    ctx,
                    calls[0],
                    lambda: found_call,
                    key=Key(key.kind, f"{key.value}:stock"),
                    proof=partial(grounds.pressed, record_id, _CAUSE),
                    between=credits,
                    after=lambda ground: stock.after_reversal(
                        ctx,
                        found_call[1].record_id,
                        key=key,
                        reason=reason,
                        day=on,
                        ground=ground,
                    ),
                )
        if answer.outcome == "done":
            _remake_assets(ctx, record_id)
    return answer


carried_by(SupplierReturn, "send", send_return, why_not=_why_not_send)


def _why_not(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    with receiving_within(ctx):
        return plain()


carried_by(SupplierReturn, "reverse", reverse_return, why_not=_why_not)


def return_facts(
    db: Session, *, tenant_id: UUID, return_id: UUID
) -> list[tuple[UUID, Decimal, Decimal]] | None:
    """For the credit note: (order line, quantity, price). None unless sent."""
    document = db.get(SupplierReturn, return_id)
    if (
        document is None
        or document.tenant_id != tenant_id
        or document.status != ReturnStatus.SENT
    ):
        return None
    out = []
    for line in _lines(db, tenant_id, return_id):
        source = db.get(GoodsReceiptLine, line.receipt_line)
        assert source is not None
        ordered = db.get(PurchaseOrderLine, source.order_line)
        assert ordered is not None
        out.append((ordered.id, Decimal(line.returned), Decimal(ordered.unit_price)))
    return out


__all__ = ["RETURN_ACTIONS", "return_facts", "reverse_return", "send_return"]
