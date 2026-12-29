"""Accepting and reversing a goods receipt, with the stock in the same save.

Stock is optional (``ports.bind_stock``). Without it, a receipt with a stock
item is refused; accepted goods never go missing from stock (D-246). The page,
API and bulk actions go by ``accept_receipt`` and ``reverse_receipt``, which make
the stock movement and keep the order's received quantities.

The supplier's bill belongs to payables: it reads ``receipt_facts`` and, with
``bind_bills``, says which bills name a receipt. A bill never moves stock, so a
rejected bill leaves none behind (D-266).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import Booking, Entry, Line
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Call,
    Command,
    Key,
    Locked,
    run_together,
)
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.rates import document_rate
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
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
    PurchaseOrderStatus,
    ReceiptStatus,
    Refused,
    ReturnStatus,
)
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    ProcurementEvidence,
    PurchaseOrder,
    PurchaseOrderLine,
    ReceiptObservationRecord,
    SupplierReturn,
)
from dotmac_procurement.ports import (
    StockIntake,
    StockLine,
    bind_bills,
    bind_stock,
)
from dotmac_procurement.vendor_people import own_vendor

_CAUSE = "goods_receipt"
_SOURCE = "procurement.goods_receipt"


#: The receipt whose stock is being handled right now.
_with_stock: ContextVar[UUID | None] = ContextVar(
    "dotmac_procurement_with_stock", default=None
)


@contextmanager
def _stock_of(receipt_id: UUID) -> Iterator[None]:
    token = _with_stock.set(receipt_id)
    try:
        yield
    finally:
        _with_stock.reset(token)


#: What accepting worked out before the locks: the receipt, and `_worked_out`.
_worked: ContextVar[tuple[UUID, Any] | None] = ContextVar(
    "dotmac_procurement_worked", default=None
)


@contextmanager
def _as_worked(receipt_id: UUID, worked: Any) -> Iterator[None]:
    token = _worked.set(None if worked is None else (receipt_id, worked))
    try:
        yield
    finally:
        _worked.reset(token)


def _changed(db: Session, receipt: GoodsReceipt) -> str | None:
    """A bill or another delivery saved since it was worked out: never the old
    price or account (D-2067). Asked under the locks, takes none."""
    found = _worked.get()
    if found is None or found[0] != receipt.id:
        return None
    if _worked_out(db, receipt.tenant_id, receipt) != found[1]:
        return "The records changed. Try again."
    return None


@contextmanager
def _once() -> Iterator[None]:
    """Two people accepting at once: the database keeps one stock movement per
    receipt, and the second is told so."""
    try:
        yield
    except IntegrityError:
        raise Refused("this receipt is already being accepted") from None


def accepted_of(line: Any) -> Decimal:
    return Decimal(line.received) - Decimal(line.refused or 0)


def _lines(db: Session, tenant_id: UUID, receipt_id: UUID) -> list[GoodsReceiptLine]:
    return list(
        db.scalars(
            select(GoodsReceiptLine)
            .where(
                GoodsReceiptLine.tenant_id == tenant_id,
                GoodsReceiptLine.receipt == receipt_id,
            )
            .order_by(GoodsReceiptLine.line)
        )
    )


def _order_lines(
    db: Session, tenant_id: UUID, ids: Iterable[UUID]
) -> dict[UUID, PurchaseOrderLine]:
    return {
        row.id: row
        for row in db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.id.in_(set(ids)),
            )
        )
    }


def _also(
    db: Session, tenant_id: UUID, receipt_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    order_id = db.scalar(
        select(GoodsReceipt.purchase_order).where(
            GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.id == receipt_id
        )
    )
    found = [line.order_line for line in _lines(db, tenant_id, receipt_id)]
    returns = db.scalars(
        select(SupplierReturn.id).where(
            SupplierReturn.tenant_id == tenant_id,
            SupplierReturn.receipt == receipt_id,
        )
    ).all()
    return {
        SupplierReturn: returns,
        PurchaseOrder: [] if order_id is None else [order_id],
        PurchaseOrderLine: found,
        ProcurementEvidence: []
        if order_id is None
        else documents.evidence_ids(db, tenant_id, order_id),
    }


def _accepted(locked: Locked, receipt: GoodsReceipt) -> dict[UUID, Decimal]:
    """What the receipt's locked lines bring in, by order line."""
    out: dict[UUID, Decimal] = {}
    for line in locked.all(GoodsReceiptLine):
        if line.receipt == receipt.id and accepted_of(line) > 0:
            out[line.order_line] = out.get(line.order_line, Decimal(0)) + accepted_of(
                line
            )
    return out


def _count_in(
    locked: Locked, receipt: GoodsReceipt, act: Act, now: datetime
) -> list[Any]:
    db = object_session(receipt)
    assert db is not None
    if why := _own_receipt(db, receipt.tenant_id, locked.actor_id, receipt.id):
        raise Refused(why)
    return count_goods(
        locked,
        _accepted(locked, receipt),
        now,
        source_owner=_SOURCE,
        source_event_id=str(receipt.id),
    )


def _count_out(
    locked: Locked, receipt: GoodsReceipt, act: Act, now: datetime
) -> list[Any]:
    return take_goods_back(locked, _accepted(locked, receipt), now, act.reason)


def _company(db: Session, tenant_id: UUID) -> str:
    return company_currency(db, tenant_id)


def rate_of(receipt: Any) -> Decimal:
    """Company money for one unit of what the receipt's order is in."""
    return Decimal(receipt.rate or 1)


def _fix_rate(ctx: ListContext, receipt: GoodsReceipt, order: PurchaseOrder) -> None:
    """Stock and assets have one value, in company money: a delivery in another
    currency keeps the rate of its day, or a typed one with why."""
    if order.currency_code == _company(ctx.db, ctx.tenant_id):
        receipt.rate = None
        return
    rate = document_rate(
        ctx.db,
        ctx.tenant_id,
        order.currency_code,
        receipt.received_on,
        actor_id=ctx.actor_id,
        document=("goods_receipt", receipt.id),
        given=receipt.rate,
        reason=receipt.rate_reason or "",
    )
    if rate is None:
        raise Refused("type the exchange rate of the day the goods came")
    receipt.rate = rate.quantize(Decimal("0.000001"), rounding=DEFAULT_ROUNDING)
    ctx.db.flush()


def _judge(locked: Locked, receipt: GoodsReceipt) -> str | None:
    order = locked.one(PurchaseOrder)
    if order is None or order.status not in (
        PurchaseOrderStatus.APPROVED,
        PurchaseOrderStatus.PARTIALLY_RECEIVED,
    ):
        return "The order is not approved and waiting for goods."
    lines = [x for x in locked.all(GoodsReceiptLine) if x.receipt == receipt.id]
    if not lines:
        return "Add what came in."
    order_lines = {row.id: row for row in locked.all(PurchaseOrderLine)}
    has_stock = False
    for line in lines:
        wanted = order_lines.get(line.order_line)
        if wanted is None or wanted.order_id != order.id:
            return "A line belongs to another order."
        refused = Decimal(line.refused or 0)
        if Decimal(line.received) <= 0 or refused > Decimal(line.received):
            return "Say what was received, and no more refused than that."
        if refused and not (line.why or "").strip():
            return "Say why goods were refused."
        has_stock = has_stock or bool(ports.stock_item(wanted) and accepted_of(line))
    db = object_session(receipt)
    assert db is not None
    if order.currency_code != _company(db, receipt.tenant_id) and not receipt.rate:
        return "Say the exchange rate of the day the goods came."
    if has_stock and _with_stock.get() != receipt.id:
        return "Accept this receipt together with its stock."
    return why_not_in(locked, _accepted(locked, receipt)) or _changed(db, receipt)


def _named_by(found: Iterable[str]) -> str:
    return f"a bill names this receipt: {', '.join(found)}"


def _guard_reversal(locked: Locked, receipt: GoodsReceipt) -> str | None:
    if any(x.status == ReturnStatus.SENT for x in locked.all(SupplierReturn)):
        return "Reverse the return to the supplier first."
    db = object_session(receipt)
    assert db is not None
    # asked again under the lock: a bill may have been booked since (D-2068)
    if found := ports.bills_naming(db, receipt.tenant_id, receipt.id):
        return _named_by(found)
    order_lines = {row.id: row for row in locked.all(PurchaseOrderLine)}
    stocked = any(
        ports.stock_item(order_lines[x.order_line]) and accepted_of(x)
        for x in locked.all(GoodsReceiptLine)
        if x.receipt == receipt.id
    )
    if stocked and _with_stock.get() != receipt.id:
        return "Reverse this receipt together with its stock."
    return why_not_out(locked, _accepted(locked, receipt))


#: What accepting and reversing also write.
_COUNTED = (
    PurchaseOrder,
    PurchaseOrderLine,
    ReceiptObservationRecord,
    ProcurementEvidence,
)


def _asset_entry(locked: Locked, value: Any, receipt: GoodsReceipt) -> Entry | None:
    """Goods that become assets are on the books at delivery, as stock is:
    the category's asset account, against what is received and not billed."""
    order = locked.one(PurchaseOrder)
    db = object_session(receipt)
    if order is None or db is None:
        return None
    ordered = {row.id: row for row in locked.all(PurchaseOrderLine)}
    company = _company(db, receipt.tenant_id)
    net: dict[tuple[UUID, UUID], Decimal] = {}
    for line_id, quantity in _accepted(locked, receipt).items():
        line = ordered[line_id]
        if line.asset_category_id is None:
            continue
        accounts = ports.asset_accounts(
            db, receipt.tenant_id, line.asset_category_id, company
        )
        if accounts is None:
            continue
        kept = next(
            (
                x.intake_account
                for x in locked.all(GoodsReceiptLine)
                if x.receipt == receipt.id
                and x.order_line == line_id
                and x.intake_account
            ),
            None,
        )
        if kept is not None:
            accounts = (accounts[0], kept)
        # counted already; the pieces take the costs their assets were made at
        numbers = [
            number
            for x in locked.all(GoodsReceiptLine)
            if x.receipt == receipt.id and x.order_line == line_id
            for number in capitalise.numbers_of(x.asset_pieces)
        ]
        worth = sum(
            capitalise.piece_costs(
                db, receipt.tenant_id, line, numbers, quantity, rate_of(receipt)
            ),
            Decimal(0),
        )
        net[accounts] = net.get(accounts, Decimal(0)) + worth
    lines = tuple(
        entry
        for (asset, intake), worth in net.items()
        if worth
        for entry in (Line(asset, debit=worth), Line(intake, credit=worth))
    )
    if not lines:
        return None
    return Entry(day=receipt.received_on, currency=company, lines=lines)


RECEIPT_ACTIONS = actions_of(
    GoodsReceipt,
    module=module,
    steps={
        "accept": Step(
            writes=_COUNTED,
            also=_also,
            blocked=_judge,
            rule=_count_in,
            booking=Booking(kind="goods_receipt", entry=_asset_entry),
        ),
        "cancel": Step(),
        "reverse": Step(
            writes=_COUNTED,
            also=_also,
            blocked=_guard_reversal,
            rule=_count_out,
            person_only=True,
            then=True,
        ),
    },
)


def _receipt(ctx: ListContext, receipt_id: UUID) -> GoodsReceipt:
    row = ctx.db.get(GoodsReceipt, receipt_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise Refused("the goods receipt was not found")
    return row


def _stock_lines(
    db: Session, tenant_id: UUID, receipt: GoodsReceipt
) -> list[StockLine]:
    """What comes into stock, each piece in company money."""
    currency = _company(db, tenant_id)
    lines = _lines(db, tenant_id, receipt.id)
    ordered = _order_lines(db, tenant_id, (x.order_line for x in lines))
    out = []
    counted: dict[UUID, Decimal] = {}
    for line in lines:
        wanted = ordered.get(line.order_line)
        item_id = None if wanted is None else ports.stock_item(wanted)
        # what becomes an asset is not also stock
        if (
            wanted is None
            or item_id is None
            or wanted.asset_category_id is not None
            or not accepted_of(line)
        ):
            continue
        # where a bill came first, the goods come in at its price
        quantity = accepted_of(line)
        before = counted.get(wanted.id, Decimal(wanted.quantity_received))
        counted[wanted.id] = before + quantity
        price = (Decimal(wanted.unit_price) * rate_of(receipt)).quantize(
            Decimal("0.000001"), rounding=DEFAULT_ROUNDING
        )
        parts = ports.billed_parts(
            db, tenant_id, wanted.id, before, quantity, price
        ) or ((quantity, price),)
        # one stock line for each price, so what each piece came in at is kept
        serials = [
            x.strip()
            for x in (line.serial_numbers or "").replace(",", "\n").splitlines()
            if x.strip()
        ]
        taken = 0
        for position, (count, at) in enumerate(parts):
            numbers = line.serial_numbers
            if len(parts) > 1 and serials:
                last = position == len(parts) - 1
                mine = serials[taken:] if last else serials[taken : taken + int(count)]
                numbers, taken = "\n".join(mine), taken + len(mine)
            out.append(
                StockLine(
                    item_id=item_id,
                    quantity=count,
                    unit_cost=at,
                    currency=currency,
                    lot_code=line.lot_code,
                    serial_numbers=numbers,
                    cause_line=line.id,
                    intake_account=line.intake_account,
                )
            )
    return out


def accept_receipt(ctx: ListContext, receipt_id: UUID, *, key: Key) -> Answer:
    """Accept the goods, bring the stock in, book it and count it on the order:
    all saved or none. A closed month refuses the lot (D-269); the same request
    or a second one books nothing twice (D-55)."""
    receipt = _receipt(ctx, receipt_id)
    order = ctx.db.get(PurchaseOrder, receipt.purchase_order)
    if order is None or order.tenant_id != ctx.tenant_id:
        raise Refused("the purchase order was not found")
    own = Call(RECEIPT_ACTIONS["accept"], Act(receipt_id), key)
    with (
        _once(),
        conflict_savepoint(ctx.db),
        _stock_of(receipt_id),
        receiving_within(ctx),
    ):
        stock: list[StockLine] = []
        worked = None
        if receipt.status == ReceiptStatus.DRAFT:
            _fix_rate(ctx, receipt, order)
            _number_pieces(ctx, receipt)
            _keep_intake(ctx, receipt)
            worked = _worked_out(ctx.db, ctx.tenant_id, receipt)
            stock = worked[0]
        if stock:
            intake = ports.stock()
            if intake is None:
                raise Refused("stock is not installed: these cannot be accepted")
            warehouse = receipt.warehouse_id
            if warehouse is None:
                raise Refused("choose the warehouse")
        becoming = receipt.status == ReceiptStatus.DRAFT
        with _as_worked(receipt_id, worked):
            if not stock:
                answer = run_together(ctx, [own])[0]
            else:
                # the delivery's own right; the stock follows on its ground
                answer = intake.with_record(
                    ctx,
                    own,
                    partial(
                        intake.prepare,
                        ctx.db,
                        tenant_id=ctx.tenant_id,
                        number=f"GR-{receipt.number}"[:40],
                        warehouse_id=warehouse,
                        day=receipt.received_on,
                        cause_kind=_CAUSE,
                        cause_id=receipt_id,
                        lines=stock,
                    ),
                    key=Key(key.kind, f"{key.value}:stock"),
                    proof=partial(grounds.pressed, receipt_id, _CAUSE),
                )
        if becoming and answer.outcome == DONE:
            _make_assets(ctx, receipt, order)
    return answer


def _intakes(
    db: Session, tenant_id: UUID, receipt: GoodsReceipt
) -> list[tuple[GoodsReceiptLine, UUID, UUID | None]]:
    """(line, order line, the account it is booked on). Writes nothing."""
    lines = _lines(db, tenant_id, receipt.id)
    ordered = _order_lines(db, tenant_id, (x.order_line for x in lines))
    taken: dict[UUID, Decimal] = {}
    out = []
    for line in lines:
        wanted = ordered.get(line.order_line)
        if wanted is None:
            continue
        before = taken.get(wanted.id, Decimal(wanted.quantity_received))
        quantity = accepted_of(line)
        taken[wanted.id] = before + quantity
        account = ports.intake_account(db, tenant_id, wanted.id, before, quantity)
        out.append((line, wanted.id, account))
    return out


def _keep_intake(ctx: ListContext, receipt: GoodsReceipt) -> None:
    """The account this delivery is booked on in this same save, kept for
    whatever clears it later."""
    kept: dict[UUID, set[UUID | None]] = {}
    for line, order_line, account in _intakes(ctx.db, ctx.tenant_id, receipt):
        line.intake_account = account
        kept.setdefault(order_line, set()).add(account)
    if any(len(found) > 1 for found in kept.values()):
        raise Refused(
            "Bills that came first booked these goods on two accounts: accept "
            "them as two deliveries, one for each bill."
        )
    ctx.db.flush()


def _worked_out(db: Session, tenant_id: UUID, receipt: GoodsReceipt) -> Any:
    """What accepting would do now: the stock lines, the account of each line
    and the pieces that become assets."""
    return (
        _stock_lines(db, tenant_id, receipt),
        {line.id: account for line, _, account in _intakes(db, tenant_id, receipt)},
        {line.id: said for line, said in _pieces(db, tenant_id, receipt)},
    )


def _pieces(
    db: Session, tenant_id: UUID, receipt: GoodsReceipt
) -> list[tuple[GoodsReceiptLine, str]]:
    """Which assets this delivery's pieces will be: the lowest numbers no
    accepted delivery of the order line holds. Writes nothing."""
    lines = _lines(db, tenant_id, receipt.id)
    ordered = _order_lines(db, tenant_id, (x.order_line for x in lines))
    out = []
    taken: dict[UUID, set[int]] = {}
    for line in lines:
        wanted = ordered.get(line.order_line)
        quantity = accepted_of(line)
        if wanted is None or wanted.asset_category_id is None or not quantity:
            continue
        if wanted.id not in taken:
            taken[wanted.id] = {
                number
                for said in db.scalars(
                    select(GoodsReceiptLine.asset_pieces)
                    .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
                    .where(
                        GoodsReceiptLine.tenant_id == tenant_id,
                        GoodsReceiptLine.order_line == wanted.id,
                        GoodsReceipt.status == ReceiptStatus.ACCEPTED,
                    )
                )
                for number in capitalise.numbers_of(said)
            }
        mine = capitalise.free_numbers(taken[wanted.id], int(quantity))
        taken[wanted.id].update(mine)
        out.append((line, ",".join(str(x) for x in mine)))
    return out


def _number_pieces(ctx: ListContext, receipt: GoodsReceipt) -> None:
    """The pieces' numbers, said before the delivery is booked."""
    for line, said in _pieces(ctx.db, ctx.tenant_id, receipt):
        line.asset_pieces = said
    ctx.db.flush()


def _withdrawable(ctx: ListContext, receipt_id: UUID) -> list[str]:
    """The assets this delivery made and still has; refused if one was used."""
    made_by = capitalise.maker()
    refs: list[str] = []
    for line in _lines(ctx.db, ctx.tenant_id, receipt_id):
        numbers = capitalise.numbers_of(line.asset_pieces)
        if not numbers:
            continue
        if made_by is None:
            raise Refused("assets are not installed: this cannot be reversed")
        start = capitalise.prefix(line.order_line)
        made = made_by.made(ctx, start)
        for number in numbers:
            if (ref := f"{start}{number}") in made:
                if why := made_by.why_not(ctx, ref):
                    raise Refused(why)
                refs.append(ref)
    return refs


def _make_assets(ctx: ListContext, receipt: GoodsReceipt, order: PurchaseOrder) -> None:
    lines = _lines(ctx.db, ctx.tenant_id, receipt.id)
    ordered = _order_lines(ctx.db, ctx.tenant_id, (x.order_line for x in lines))
    for line in lines:
        wanted = ordered.get(line.order_line)
        if wanted is None or wanted.asset_category_id is None or not accepted_of(line):
            continue
        capitalise.receive(
            ctx,
            line=line,
            ordered=wanted,
            quantity=accepted_of(line),
            currency=_company(ctx.db, ctx.tenant_id),
            day=receipt.received_on,
            supplier=order.supplier_ref,
            rate=rate_of(receipt),
        )


def reverse_receipt(
    ctx: ListContext, receipt_id: UUID, *, key: Key, day: date, reason: str
) -> Answer:
    """The goods go out of stock again, the booking is reversed and the order
    waits for them again. Refused while a bill names the receipt, or when the
    pieces are gone."""
    receipt = _receipt(ctx, receipt_id)
    if found := ports.bills_naming(ctx.db, ctx.tenant_id, receipt_id):
        raise Refused(_named_by(found))
    order = ctx.db.get(PurchaseOrder, receipt.purchase_order)
    assert order is not None
    refs = (
        _withdrawable(ctx, receipt_id)
        if receipt.status == ReceiptStatus.ACCEPTED
        else []
    )
    calls: list[Call | tuple[Command, Any, Key]] = [
        Call(
            RECEIPT_ACTIONS["reverse"],
            Act(receipt_id, reason=reason),
            key,
            partial(_withdraw_assets, ctx, refs, reason or "the receipt was reversed"),
        )
    ]
    accepted = receipt.status == ReceiptStatus.ACCEPTED
    stock = accepted and bool(_stock_lines(ctx.db, ctx.tenant_id, receipt))
    with conflict_savepoint(ctx.db), _stock_of(receipt_id):
        if not stock:
            answer = run_together(ctx, calls)[0]
        else:
            intake = ports.stock()
            if intake is None:
                raise Refused("stock is not installed: it cannot be taken out")
            found_call = intake.prepare_reversal(
                ctx.db,
                tenant_id=ctx.tenant_id,
                cause_kind=_CAUSE,
                cause_id=receipt_id,
                day=day,
                reason=reason,
            )
            assert found_call is not None
            with intake.undoing(_CAUSE, receipt_id):
                answer = intake.with_record(
                    ctx,
                    calls[0],
                    lambda: found_call,
                    key=Key(key.kind, f"{key.value}:stock"),
                    proof=partial(grounds.pressed, receipt_id, _CAUSE),
                    after=lambda ground: intake.after_reversal(
                        ctx,
                        found_call[1].record_id,
                        key=key,
                        reason=reason,
                        day=day,
                        ground=ground,
                    ),
                )
    return answer


def _withdraw_assets(ctx: ListContext, refs: list[str], reason: str) -> None:
    """Inside the reversing command, which the assets' own step needs."""
    if refs:
        made_by = capitalise.maker()
        assert made_by is not None
        for ref in refs:
            made_by.withdraw(ctx, ref, reason)


def _why_not(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    """As the page asks: judged with the stock and the percentage it would have."""
    if why := _own_receipt(ctx.db, ctx.tenant_id, ctx.actor_id, record_id):
        return why
    with _stock_of(record_id), receiving_within(ctx):
        return plain()


def _own_receipt(
    db: Session, tenant_id: UUID, person: str, receipt_id: UUID
) -> str | None:
    found = db.execute(
        select(PurchaseOrder.supplier_party_id, PurchaseOrder.created_at)
        .join(GoodsReceipt, GoodsReceipt.purchase_order == PurchaseOrder.id)
        .where(GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.id == receipt_id)
    ).one_or_none()
    supplier, since = found if found else (None, None)
    return own_vendor(db, tenant_id, person, supplier, since)


def _accept(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    return accept_receipt(ctx, record_id, key=key)


def _reverse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    on = day or company_day(ctx.db, ctx.tenant_id, ctx.now)
    return reverse_receipt(ctx, record_id, key=key, day=on, reason=reason)


# Page, API and bulk accept and reverse with the stock, and no other way.
carried_by(GoodsReceipt, "accept", _accept, why_not=_why_not)
carried_by(GoodsReceipt, "reverse", _reverse, why_not=_why_not)


def receipt_facts(
    db: Session, *, tenant_id: UUID, receipt_id: UUID
) -> tuple[str, list[tuple[UUID, Decimal, Decimal]]] | None:
    """For the supplier's bill: the supplier and, for each order line, how much
    was accepted and at what price. None unless accepted."""
    receipt = db.get(GoodsReceipt, receipt_id)
    if (
        receipt is None
        or receipt.tenant_id != tenant_id
        or receipt.status != ReceiptStatus.ACCEPTED
    ):
        return None
    order = db.get(PurchaseOrder, receipt.purchase_order)
    assert order is not None
    lines = _lines(db, tenant_id, receipt_id)
    ordered = _order_lines(db, tenant_id, (x.order_line for x in lines))
    return order.supplier_ref, [
        (x.order_line, accepted_of(x), Decimal(ordered[x.order_line].unit_price))
        for x in lines
        if accepted_of(x) > 0
    ]


#: The tables the questions about orders below read, by full name: for a reader
#: that has to declare what it reads (a money check).
ORDER_TABLES: Final = (PurchaseOrder.__table__.fullname,)


def order_standing_facts(
    db: Session, tenant_id: UUID, order_id: UUID
) -> dict[str, Any] | None:
    """One order's supplier, currency and state; the order stays locked.

    Asks no right: the caller asks its own."""
    order = db.scalars(
        select(PurchaseOrder)
        .where(PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.id == order_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if order is None:
        return None
    return {
        "supplier_refs": tuple(
            str(x) for x in (order.supplier_ref, order.supplier_party_id) if x
        ),
        "currency_code": str(order.currency_code),
        "status": str(getattr(order.status, "value", order.status)),
    }


def orders_in_status(
    tenant_id: UUID, statuses: Iterable[PurchaseOrderStatus]
) -> Select[tuple[UUID]]:
    """The ids of the company's orders in these states, as a question to put
    inside another one, so that a list stays one question.

    Asks no right: the caller asks its own."""
    return select(PurchaseOrder.id).where(
        PurchaseOrder.tenant_id == tenant_id,
        PurchaseOrder.status.in_(tuple(statuses)),
    )


def order_suppliers(
    db: Session, tenant_id: UUID, order_ids: Iterable[UUID]
) -> dict[UUID, tuple[frozenset[str], str]]:
    """For each order: what names its supplier, and its currency. One question.

    Asks no right: the caller asks its own."""
    rows = db.execute(
        select(
            PurchaseOrder.id,
            PurchaseOrder.supplier_ref,
            PurchaseOrder.supplier_party_id,
            PurchaseOrder.currency_code,
        ).where(
            PurchaseOrder.tenant_id == tenant_id,
            PurchaseOrder.id.in_(set(order_ids)),
        )
    )
    return {
        order_id: (frozenset(str(x) for x in (typed, party) if x), str(currency))
        for order_id, typed, party, currency in rows
    }


def order_line_ids(db: Session, tenant_id: UUID, order_id: UUID) -> list[UUID]:
    """The lines of one order.

    Asks no right: the caller asks its own."""
    return list(
        db.scalars(
            select(PurchaseOrderLine.id).where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.order_id == order_id,
            )
        )
    )


def billing_facts(
    db: Session,
    tenant_id: UUID,
    order_line_ids: Iterable[UUID],
    *,
    lock: bool = True,
) -> dict[UUID, dict[str, Any]]:
    """For the supplier's bill, by order line; the orders, then the order lines
    stay locked. ``lock=False``: only a look."""

    def held(query: Any) -> Any:
        query = query.execution_options(populate_existing=True)
        return query.with_for_update() if lock else query

    wanted = set(order_line_ids)
    named = select(PurchaseOrderLine.order_id).where(
        PurchaseOrderLine.tenant_id == tenant_id, PurchaseOrderLine.id.in_(wanted)
    )
    orders = {
        order.id: order
        for order in db.scalars(
            held(
                select(PurchaseOrder)
                .where(
                    PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.id.in_(named)
                )
                .order_by(PurchaseOrder.id)
            )
        )
    }
    lines = db.scalars(
        held(
            select(PurchaseOrderLine)
            .where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.id.in_(wanted),
            )
            .order_by(PurchaseOrderLine.id)
        )
    ).all()
    out: dict[UUID, dict[str, Any]] = {}
    for line in lines:
        order = orders[line.order_id]
        receipts = db.scalars(
            select(GoodsReceipt.id)
            .join(GoodsReceiptLine, GoodsReceiptLine.receipt == GoodsReceipt.id)
            .where(
                GoodsReceipt.tenant_id == tenant_id,
                GoodsReceiptLine.order_line == line.id,
                GoodsReceipt.status == ReceiptStatus.ACCEPTED,
            )
        ).all()
        out[line.id] = {
            "order_id": order.id,
            "status": str(getattr(order.status, "value", order.status)),
            "supplier_refs": tuple(
                str(x) for x in (order.supplier_ref, order.supplier_party_id) if x
            ),
            "currency_code": order.currency_code,
            "ordered": Decimal(line.quantity_ordered),
            "received": Decimal(line.quantity_received),
            "unit_price": Decimal(line.unit_price),
            "receipts": frozenset(receipts),
            "makes_assets": line.asset_category_id is not None,
        }
    return out


__all__ = [
    "ORDER_TABLES",
    "RECEIPT_ACTIONS",
    "StockIntake",
    "StockLine",
    "accept_receipt",
    "accepted_of",
    "billing_facts",
    "bind_bills",
    "bind_stock",
    "order_line_ids",
    "order_standing_facts",
    "order_suppliers",
    "orders_in_status",
    "receipt_facts",
    "reverse_receipt",
]
