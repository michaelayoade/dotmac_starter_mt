"""What a supplier's price does to stock and assets: the joins payables,
procurement, inventory and assets may not make themselves."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import NAMESPACE_OID, UUID, uuid5

from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_accounting.own_journals import named_account
from dotmac_inventory.models import (
    StockDocument,
    StockDocumentLine,
    StockPostingAccounts,
)
from dotmac_inventory.price import (
    PriceLine,
    book_price_draft,
    draft_price_difference,
    price_booking_calls,
    price_undo_calls,
    undo_price_difference,
)
from dotmac_kernel.booking import Entry, Line, bound_ledger, has_books
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Role
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.role_rights import roles_with
from dotmac_payables import SupplierInvoiceLine, grounds, match
from dotmac_payables.capitalise import EXPENSED, check_way
from dotmac_payables.match import BilledLine, CreditedLine, Drafted
from dotmac_payables.receipt_booking import PRICE_LEFT
from dotmac_payables.records import SupplierBill, SupplierBillLine
from dotmac_payables.returns import returned_worth
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    SupplierReturn,
    SupplierReturnLine,
)
from dotmac_procurement.ports import stock_item
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.example import intake_accounts

_CENT = Decimal("0.01")
_SIX = Decimal("0.000001")
ASSET_COST = "assets.asset.cost"
_NOT_ALL_IN = (
    "Not all the goods of this bill line are in yet: credit them after "
    "delivery, or leave the bill line empty."
)


def _accounts(db: Session, tenant_id: UUID) -> Any:
    found = db.scalars(
        select(StockPostingAccounts).where(StockPostingAccounts.tenant_id == tenant_id)
    ).first()
    return None if found is None or not found.books else found


#: (how many, what each came in at, lot, warehouse, the delivery's rate, the
#: delivery's "received, not yet billed" account)
Piece = tuple[Any, ...]


def _came_in(db: Session, tenant_id: UUID, order_line: UUID) -> list[Piece]:
    """The pieces of an order line that are in stock or gone from it, in the
    order they came. What was sent back is taken off the end of its
    delivery."""
    lines = {
        str(line.id): (line, receipt)
        for line, receipt in db.execute(
            select(GoodsReceiptLine, GoodsReceipt)
            .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
            .where(
                GoodsReceiptLine.tenant_id == tenant_id,
                GoodsReceiptLine.order_line == order_line,
            )
        )
    }
    moved = db.execute(
        select(StockDocumentLine)
        .join(StockDocument, StockDocument.id == StockDocumentLine.document)
        .where(
            StockDocumentLine.tenant_id == tenant_id,
            StockDocumentLine.cause_line.in_(list(lines)),
            StockDocument.caused_by_kind == "goods_receipt",
            StockDocument.status == "booked",
        )
        .order_by(StockDocument.created_at, StockDocumentLine.line)
    ).scalars()
    per_line: dict[str, list[Any]] = {}
    for one in moved:
        per_line.setdefault(str(one.cause_line), []).append(one)
    out = []
    for receipt_line, segments in per_line.items():
        line, receipt = lines[receipt_line]
        back = sum(
            db.scalars(
                select(SupplierReturnLine.returned)
                .join(
                    SupplierReturn,
                    SupplierReturn.id == SupplierReturnLine.supplier_return,
                )
                .where(
                    SupplierReturnLine.tenant_id == tenant_id,
                    SupplierReturnLine.receipt_line == line.id,
                    SupplierReturn.status == "sent",
                )
            ),
            Decimal(0),
        )
        kept: list[Piece] = []
        for segment in reversed(segments):
            gone = min(back, segment.quantity)
            back -= gone
            if segment.quantity > gone:
                kept.append(
                    (
                        segment.quantity - gone,
                        Decimal(segment.unit_cost),
                        segment.lot_code,
                        receipt.warehouse_id,
                        Decimal(receipt.rate or 1),
                        line.intake_account,
                    )
                )
        out.extend(reversed(kept))
    return out


def _span(pieces: Sequence[Piece], before: Decimal, quantity: Decimal) -> list[Piece]:
    """Those of ``pieces`` that stand after the first ``before``."""
    end, start, out = before + quantity, Decimal(0), []
    for count, *rest in pieces:
        part = min(start + count, end) - max(start, before)
        if part > 0:
            out.append((part, *rest))
        start += count
    return out


class _Grouped:
    """One price line for each item, lot and "received, not billed" account,
    however many deliveries."""

    def __init__(self) -> None:
        self.held: dict[tuple[UUID, str | None, UUID | None], list[Any]] = {}

    def add(
        self,
        item: UUID,
        lot: str | None,
        warehouse: UUID,
        quantity: Decimal,
        value: Decimal,
        account: UUID | None,
    ) -> None:
        key = (item, lot, account)
        found = self.held.setdefault(key, [Decimal(0), Decimal(0), warehouse])
        found[0] += quantity
        found[1] += value

    def lines(self) -> list[PriceLine]:
        return [
            PriceLine(
                item, quantity, (value / quantity).quantize(_SIX), lot, place, account
            )
            for (item, lot, account), (quantity, value, place) in self.held.items()
            if value
        ]


def _stock_order_line(
    db: Session, tenant_id: UUID, order_line: UUID
) -> tuple[Any, Any, UUID] | None:
    line = db.get(PurchaseOrderLine, order_line)
    if line is None or line.tenant_id != tenant_id or line.asset_category_id:
        return None
    item = stock_item(line)
    if not item:
        return None
    order = db.get(PurchaseOrder, line.order_id)
    assert order is not None
    return line, order, item


def _cent(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _differences(
    ctx: ListContext, billed: Sequence[BilledLine]
) -> tuple[list[PriceLine], str | None, dict[UUID | None, Decimal]]:
    """The bill's price against what each billed piece already in came in at,
    at the delivery's rate, and, by the delivery's "received, not billed"
    account, what the bill's rate differs from it. Pieces still to come take
    the billed price and rate when they arrive."""
    if _accounts(ctx.db, ctx.tenant_id) is None:
        return [], None, {}
    grouped, note = _Grouped(), None
    # per account: what the bill took off and what really came in
    left: dict[UUID | None, Decimal] = {}
    foreign = False
    for one in billed:
        found = _stock_order_line(ctx.db, ctx.tenant_id, one.order_line_id)
        if found is None:
            continue
        line, _, item = found
        arrived = min(one.before + one.quantity, Decimal(line.quantity_received))
        arrived -= one.before
        if arrived <= 0:
            continue
        pieces = _span(_came_in(ctx.db, ctx.tenant_id, line.id), one.before, arrived)
        here: dict[UUID | None, list[Piece]] = {}
        for piece in pieces:
            here.setdefault(piece[5], []).append(piece)
        missing = arrived - sum((x[0] for x in pieces), Decimal(0))
        if missing > 0:
            here.setdefault(None, [])
        for account, mine in here.items():
            count = sum((x[0] for x in mine), Decimal(0))
            if account is None and missing > 0:
                count += missing
            left[account] = (
                left.get(account, Decimal(0))
                + _cent(_cent(one.price * count) * one.rate)
                - _cent(sum((x[1] * x[0] for x in mine), Decimal(0)))
            )
        for count, cost, lot, warehouse, delivered, account in pieces:
            grouped.add(
                item,
                lot,
                warehouse,
                count,
                (one.price * delivered - cost) * count,
                account,
            )
            foreign = foreign or delivered != one.rate
        if missing > 0:
            note = (
                f"{PRICE_LEFT} for pieces with no stock entry: it "
                "stays on received, not billed"
            )
    found_lines = grouped.lines()
    if not foreign:
        return found_lines, note, {}
    # what is really left of what the bill took off, so not a cent stays
    for x in found_lines:
        left[x.intake_account] -= _cent(x.quantity * x.difference)
    return found_lines, note, left


def _move_shares(
    ctx: ListContext,
    kind: str,
    document_id: UUID,
    day: date,
    lines: Iterable[tuple[str, UUID, Decimal, Decimal, Decimal]],
    sign: int,
) -> None:
    """A bill or credit line stands on one account; where its pieces came in on
    others, their share is moved there in the same save. Each line: (account it
    stands on, order line, pieces billed before, pieces, company amount)."""
    today = intake_accounts.today(ctx.db, ctx.tenant_id)
    if today is None:
        return
    moves: dict[UUID, Decimal] = {}
    for said, order_line, before, quantity, amount in lines:
        on = intake_accounts.as_account(said)
        ordered = ctx.db.get(PurchaseOrderLine, order_line)
        if (
            on is None
            or ordered is None
            or not (ordered.asset_category_id or stock_item(ordered))
        ):
            continue
        parts = intake_accounts.parts(
            ctx.db, ctx.tenant_id, order_line, before, quantity
        )
        # a line that stands on no receiving account is an ordinary cost
        if on != today and on not in {account for _, account in parts}:
            continue
        for count, account in parts:
            other = account or today
            if other == on:
                continue
            share = _cent(amount * count / quantity) * sign
            moves[other] = moves.get(other, Decimal(0)) + share
            moves[on] = moves.get(on, Decimal(0)) - share
    entries = tuple(
        Line(account, debit=value) if value > 0 else Line(account, credit=-value)
        for account, value in moves.items()
        if value
    )
    if entries:
        _book(ctx, "payables", kind, document_id, day, entries)


def _book(
    ctx: ListContext,
    owner: str,
    kind: str,
    document_id: UUID,
    day: date,
    lines: tuple[Line, ...],
) -> None:
    bound_ledger().book(
        ctx.db,
        tenant_id=ctx.tenant_id,
        owner=owner,
        kind=kind,
        document_id=document_id,
        entry=Entry(
            day=day, currency=company_currency(ctx.db, ctx.tenant_id), lines=lines
        ),
        actor_id=ctx.actor_id,
    )


def _bill_shares(
    ctx: ListContext, invoice_id: UUID, billed: Sequence[BilledLine]
) -> list[tuple[str, UUID, Decimal, Decimal, Decimal]]:
    on = dict(
        ctx.db.execute(
            select(
                SupplierInvoiceLine.order_line_id,
                SupplierInvoiceLine.posting_account_ref,
            ).where(
                SupplierInvoiceLine.tenant_id == ctx.tenant_id,
                SupplierInvoiceLine.invoice_id == invoice_id,
                SupplierInvoiceLine.order_line_id.is_not(None),
            )
        ).all()
    )
    return [
        (
            on[x.order_line_id],
            x.order_line_id,
            x.before,
            x.quantity,
            _cent(_cent(x.price * x.quantity) * x.rate),
        )
        for x in billed
        if x.order_line_id in on
    ]


def _by_account(
    ctx: ListContext,
    billed: Sequence[BilledLine],
    rate_part: Decimal,
    stock: Mapping[UUID | None, Decimal],
) -> dict[UUID | None, Decimal]:
    """The rate difference by receiving account: stock's as worked out, the
    assets' shared over the accounts their pieces came in on, by value."""
    out = dict(stock)
    if not rate_part:
        return out
    weights: dict[UUID | None, Decimal] = {}
    for one in billed:
        ordered = ctx.db.get(PurchaseOrderLine, one.order_line_id)
        if ordered is None or ordered.asset_category_id is None:
            continue
        for count, account in intake_accounts.parts(
            ctx.db, ctx.tenant_id, one.order_line_id, one.before, one.quantity
        ):
            weights[account] = weights.get(account, Decimal(0)) + count * one.price
    total = sum(weights.values(), Decimal(0))
    rest = rate_part
    for account, weight in list(weights.items())[1:]:
        share = _cent(rate_part * weight / total) if total else Decimal(0)
        out[account] = out.get(account, Decimal(0)) + share
        rest -= share
    first = next(iter(weights), None)
    out[first] = out.get(first, Decimal(0)) + rest
    return out


_RATE_PART = "bill_rate_difference"
#: The share of a bill or credit line that another delivery's account takes.
_BILL_PART = "bill_intake_part"
_CREDIT_PART = "credit_intake_part"


def _book_rate_part(
    ctx: ListContext,
    owner: str,
    kind: str,
    document_id: UUID,
    day: date,
    amounts: Mapping[UUID, Decimal],
) -> None:
    """Moves each amount to exchange difference from its account: what two
    rates make of one price is never stock, cost or a price difference."""
    if not any(amounts.values()):
        return
    try:
        other = named_account(ctx.db, ctx.tenant_id, EXCHANGE_DIFFERENCE)
    except ValueError as exc:
        raise ConflictError(str(exc)) from exc
    lines: list[Line] = []
    for held, amount in amounts.items():
        if not amount:
            continue
        debit, credit = (other, held) if amount > 0 else (held, other)
        lines += [Line(debit, debit=abs(amount)), Line(credit, credit=abs(amount))]
    _book(ctx, owner, kind, document_id, day, tuple(lines))


def _unbook_rate_part(
    ctx: ListContext, owner: str, kind: str, document_id: UUID, day: date, reason: str
) -> None:
    if has_books():
        bound_ledger().reverse(
            ctx.db,
            tenant_id=ctx.tenant_id,
            owner=owner,
            kind=kind,
            document_id=document_id,
            day=day,
            reason=reason or "it was reversed",
            actor_id=ctx.actor_id,
        )


_RETURN_RATE = "return_rate_difference"


def _difference(books: Any) -> UUID:
    if not books.difference_account:
        raise ConflictError("Set the price difference account first.")
    return UUID(books.difference_account)


def book_return_rate(
    ctx: ListContext,
    return_id: UUID,
    day: date,
    delivered: Decimal,
    lines: Sequence[tuple[UUID, Decimal, Decimal]],
) -> None:
    """Goods sent back clear "received, not billed" at the bill's rate; what
    that differs from the delivery's is exchange difference, not price."""
    found = _accounts(ctx.db, ctx.tenant_id)
    if found is None:
        return
    part = Decimal(0)
    for order_line, quantity, price in lines:
        ordered = ctx.db.get(PurchaseOrderLine, order_line)
        if ordered is None or not (ordered.asset_category_id or stock_item(ordered)):
            continue
        billed = returned_worth(
            ctx.db, ctx.tenant_id, order_line, quantity, price * delivered
        )
        foreign = returned_worth(
            ctx.db, ctx.tenant_id, order_line, quantity, price, rated=False
        )
        part += _cent(billed) - _cent(foreign * delivered)
    _book_rate_part(
        ctx,
        "procurement",
        _RETURN_RATE,
        return_id,
        day,
        {_difference(found): -part} if part else {},
    )


def unbook_return_rate(
    ctx: ListContext, return_id: UUID, day: date, reason: str
) -> None:
    _unbook_rate_part(ctx, "procurement", _RETURN_RATE, return_id, day, reason)


def _direct_or_ordered_asset(db: Session, tenant_id: UUID, line: Any) -> bool:
    if line.asset_category_id is not None:
        return True
    if not line.order_line:
        return False
    ordered = db.get(PurchaseOrderLine, UUID(str(line.order_line)))
    return ordered is not None and ordered.asset_category_id is not None


def _price_moved(db: Session, tenant_id: UUID, cause: UUID) -> bool:
    return (
        db.scalar(
            select(StockDocument.id)
            .where(
                StockDocument.tenant_id == tenant_id,
                StockDocument.caused_by_kind == "bill_price",
                StockDocument.caused_by == str(cause),
                StockDocument.status == "booked",
            )
            .limit(1)
        )
        is not None
    )


def refusal(db: Session, tenant_id: UUID, right: str) -> str:
    """Which right is missing and who has it, in words."""
    spec = active_permissions().require(right)
    names = db.scalars(
        select(Role.name)
        .where(
            Role.tenant_id == tenant_id,
            Role.slug.in_(roles_with(db, tenant_id, right)),
            Role.retired_at.is_(None),
        )
        .order_by(Role.name)
    ).all()
    who = (
        f"Someone with the role {' or '.join(names)} can do it."
        if names
        else "An administrator can give it to you."
    )
    said = spec.description.rstrip(".")
    return f'Nothing was booked. You do not have the right "{said}". {who}'


def _credited_stock(
    ctx: ListContext, lines: Sequence[CreditedLine], rate: Decimal
) -> list[PriceLine]:
    """What a price credit takes off the stock its bill lines brought in."""
    grouped = _Grouped()
    for one in lines:
        named = one.bill_line
        if (
            _direct_or_ordered_asset(ctx.db, ctx.tenant_id, named)
            or not named.order_line
            or _accounts(ctx.db, ctx.tenant_id) is None
        ):
            continue
        found = _stock_order_line(ctx.db, ctx.tenant_id, UUID(str(named.order_line)))
        if found is None:
            continue
        line, _, item = found
        pieces = _span(
            _came_in(ctx.db, ctx.tenant_id, line.id), one.before, named.billed
        )
        if sum((x[0] for x in pieces), Decimal(0)) < named.billed:
            raise ConflictError(_NOT_ALL_IN)
        for count, _, lot, warehouse, _, account in pieces:
            share = -one.amount * rate * count / named.billed
            grouped.add(item, lot, warehouse, count, share, account)
    return grouped.lines()


class _PriceBooks:
    def __init__(self, assets: Any) -> None:
        self.assets = assets

    def _need(self, ctx: ListContext, right: str) -> None:
        if not ctx.can(right):
            raise ForbiddenError(refusal(ctx.db, ctx.tenant_id, right))

    def gate(
        self, ctx: ListContext, what: str, record: Any, lines: Sequence[Any]
    ) -> None:
        db, tenant_id = ctx.db, ctx.tenant_id
        if what == "bill_ask":
            # the voter is asked nothing later, so whatever could move is asked
            # now, delivered yet or not
            self.gate(ctx, "bill", record, lines)
            for line in lines:
                if not line.order_line:
                    continue
                ordered = db.get(PurchaseOrderLine, UUID(str(line.order_line)))
                if ordered is None or line.unit_price == ordered.unit_price:
                    continue
                if ordered.asset_category_id is not None:
                    self._need(ctx, ASSET_COST)
        elif what == "bill":
            seen: dict[UUID, Decimal] = {}
            for line in lines:
                if line.asset_category_id is not None:
                    self._need(ctx, ASSET_COST)
                if not line.order_line:
                    continue
                order_line = UUID(str(line.order_line))
                before = seen.get(order_line)
                if before is None:
                    before = match.billed_before(
                        db, tenant_id, order_line, uuid5(NAMESPACE_OID, "none")
                    )
                seen[order_line] = before + line.billed
                ordered = db.get(PurchaseOrderLine, order_line)
                if (
                    ordered is not None
                    and ordered.asset_category_id is not None
                    and line.unit_price != ordered.unit_price
                    and ordered.quantity_received > before
                ):
                    self._need(ctx, ASSET_COST)
        elif what == "credit":
            for one in lines:
                if _direct_or_ordered_asset(db, tenant_id, one.bill_line):
                    self._need(ctx, ASSET_COST)

    def settle(
        self,
        ctx: ListContext,
        bill: Any,
        invoice_id: UUID,
        lines: Sequence[BilledLine],
        rate_part: Decimal,
        drafted: Drafted,
    ) -> str | None:
        found, note, stock_rate_part = _differences(ctx, lines)
        _book_drafted(ctx, invoice_id, drafted, found)
        today = intake_accounts.today(ctx.db, ctx.tenant_id)
        if today is None:
            if _accounts(ctx.db, ctx.tenant_id) and (rate_part or stock_rate_part):
                raise ConflictError("Set the received, not billed account first.")
        else:
            _move_shares(
                ctx,
                _BILL_PART,
                invoice_id,
                bill.billed_on,
                _bill_shares(ctx, invoice_id, lines),
                1,
            )
            amounts: dict[UUID, Decimal] = {}
            for account, amount in _by_account(
                ctx, lines, rate_part, stock_rate_part
            ).items():
                held = account or today
                amounts[held] = amounts.get(held, Decimal(0)) + amount
            _book_rate_part(
                ctx, "payables", _RATE_PART, invoice_id, bill.billed_on, amounts
            )
        return note

    def prepare(
        self, ctx: ListContext, day: date, lines: Sequence[BilledLine]
    ) -> Drafted:
        return _drafted(ctx, day, _differences(ctx, lines)[0])

    def undoing(
        self, ctx: ListContext, cause_id: UUID, reason: str, day: date
    ) -> tuple[tuple[Any, Any], ...]:
        return tuple(price_undo_calls(ctx, cause_id, reason=reason, day=day))

    def unsettle(
        self, ctx: ListContext, invoice_id: UUID, reason: str, day: date
    ) -> None:
        undo_price_difference(
            ctx, invoice_id, reason=reason, day=day, ground=grounds.current()
        )
        _unbook_rate_part(ctx, "payables", _RATE_PART, invoice_id, day, reason)
        _unbook_rate_part(ctx, "payables", _BILL_PART, invoice_id, day, reason)

    def accounts(self, db: Session, tenant_id: UUID) -> tuple[str | None, str | None]:
        found = _accounts(db, tenant_id)
        if found is None:
            return None, None
        return found.intake_account, found.difference_account

    def prepare_credit(
        self,
        ctx: ListContext,
        credit: Any,
        lines: Sequence[CreditedLine],
        rate: Decimal,
    ) -> Drafted:
        return _drafted(ctx, credit.credited_on, _credited_stock(ctx, lines, rate))

    def credit(
        self,
        ctx: ListContext,
        credit: Any,
        lines: Sequence[CreditedLine],
        drafted: Drafted,
    ) -> dict[UUID, str]:
        rate = Decimal(credit.rate or 1)
        ways: dict[UUID, str] = {}
        for one in lines:
            if _direct_or_ordered_asset(ctx.db, ctx.tenant_id, one.bill_line):
                went = self._lower_assets(
                    ctx, one, credit.credited_on, rate, sign=-1, mark=""
                )
                ways[one.credit_line] = ",".join(went)
        _book_drafted(ctx, credit.id, drafted, _credited_stock(ctx, lines, rate))
        _move_shares(
            ctx,
            _CREDIT_PART,
            credit.id,
            credit.credited_on,
            [
                (
                    str(x.bill_line.expense_account),
                    UUID(str(x.bill_line.order_line)),
                    x.before,
                    Decimal(x.bill_line.billed),
                    _cent(x.amount * rate),
                )
                for x in lines
                if x.bill_line.order_line
            ],
            -1,
        )
        return ways

    def uncredit(
        self,
        ctx: ListContext,
        credit: Any,
        lines: Sequence[CreditedLine],
        reason: str,
        day: date,
    ) -> None:
        undo_price_difference(
            ctx, credit.id, reason=reason, day=day, ground=grounds.current()
        )
        _unbook_rate_part(ctx, "payables", _CREDIT_PART, credit.id, day, reason)
        for one in lines:
            if _direct_or_ordered_asset(ctx.db, ctx.tenant_id, one.bill_line):
                rate = Decimal(credit.rate or 1)
                self._lower_assets(ctx, one, day, rate, sign=1, mark=":undo")

    def _lower_assets(
        self,
        ctx: ListContext,
        one: CreditedLine,
        day: date,
        rate: Decimal,
        *,
        sign: int,
        mark: str,
    ) -> list[str]:
        """Where each piece's share went; an undoing must go the same way."""
        named = one.bill_line
        order_line = None
        if named.asset_category_id is not None:
            made = self.assets.made(ctx, f"bill_line:{named.id}:")
            refs = sorted(made)
        else:
            order_line = UUID(str(named.order_line))
            start = f"order_line:{order_line}:"
            made = self.assets.made(ctx, start)
            refs = [
                f"{start}{x.partition(':')[0]}"
                for x in (named.asset_pieces or "").split(",")
                if x
            ]
        if not refs or len(refs) < named.billed or any(x not in made for x in refs):
            raise ConflictError(_NOT_ALL_IN)
        amount = _cent(one.amount * rate)
        share = _cent(amount / len(refs))
        shares = [share] * (len(refs) - 1) + [amount - share * (len(refs) - 1)]
        booked = one.ways.split(",")
        went: list[str] = []
        for position, (ref, part) in enumerate(zip(refs, shares, strict=True)):
            way = ""
            if part:
                answer = self.assets.correct(
                    ctx,
                    order_line=order_line,
                    ref=ref,
                    difference=part * sign,
                    correction_ref=f"credit_line:{one.credit_line}{mark}",
                    day=day,
                )
                way = EXPENSED if answer == "expense" else ""
                if mark:
                    check_way(
                        dict(enumerate(booked)).get(position, ""),
                        answer,
                        self.assets.gone(ctx, ref),
                        "enter the price on a new bill instead",
                    )
            went.append(way)
        return went

    def return_accounts(
        self, db: Session, tenant_id: UUID, return_number: str
    ) -> Mapping[UUID, str]:
        """By order line, the account the delivery sent back was booked on: the
        supplier's credit clears that one, not the bill's."""
        rows = db.execute(
            select(GoodsReceiptLine.order_line, GoodsReceiptLine.intake_account)
            .join(
                SupplierReturnLine,
                SupplierReturnLine.receipt_line == GoodsReceiptLine.id,
            )
            .join(
                SupplierReturn,
                SupplierReturn.id == SupplierReturnLine.supplier_return,
            )
            .where(
                SupplierReturn.tenant_id == tenant_id,
                SupplierReturn.number == return_number,
                SupplierReturn.status == "sent",
                GoodsReceiptLine.intake_account.is_not(None),
            )
        )
        out = {}
        for order_line, account in rows:
            ordered = db.get(PurchaseOrderLine, order_line)
            if ordered is not None and (
                ordered.asset_category_id or stock_item(ordered)
            ):
                out[order_line] = str(account)
        return out

    def returned(
        self, db: Session, tenant_id: UUID, return_number: str
    ) -> Mapping[UUID, Decimal]:
        rows = db.execute(
            select(GoodsReceiptLine.order_line, SupplierReturnLine.returned)
            .join(
                SupplierReturnLine,
                SupplierReturnLine.receipt_line == GoodsReceiptLine.id,
            )
            .join(
                SupplierReturn,
                SupplierReturn.id == SupplierReturnLine.supplier_return,
            )
            .where(
                SupplierReturn.tenant_id == tenant_id,
                SupplierReturn.number == return_number,
                SupplierReturn.status == "sent",
            )
        )
        out: dict[UUID, Decimal] = {}
        for order_line, quantity in rows:
            out[order_line] = out.get(order_line, Decimal(0)) + quantity
        return out


def _drafted(ctx: ListContext, day: date, lines: list[PriceLine]) -> Drafted:
    if not lines:
        return Drafted()
    document_id = draft_price_difference(ctx, day, lines)
    return Drafted(tuple(price_booking_calls(document_id)), tuple(lines), document_id)


def _book_drafted(
    ctx: ListContext, cause: UUID, drafted: Drafted, lines: list[PriceLine]
) -> None:
    """The draft was worked out before the locks: never an old amount."""
    if tuple(lines) != drafted.lines:
        raise ConflictError("The records changed. Try again.", code="record_changed")
    if drafted.document_id is not None:
        book_price_draft(ctx, drafted.document_id, cause, ground=grounds.current())


def bills_holding(db: Session, tenant_id: UUID, document_id: UUID) -> list[str]:
    """The bills that hold a delivery: those naming it, and those that since
    moved the value of its goods, which reversing it would leave behind."""
    found = list(match.bills_naming(db, tenant_id, document_id))
    order_lines = db.scalars(
        select(GoodsReceiptLine.order_line).where(
            GoodsReceiptLine.tenant_id == tenant_id,
            GoodsReceiptLine.receipt == document_id,
        )
    ).all()
    if not order_lines:
        return found
    for bill_id, number, pieces in db.execute(
        select(SupplierBill.id, SupplierBill.number, SupplierBillLine.asset_pieces)
        .join(SupplierBillLine, SupplierBillLine.bill == SupplierBill.id)
        .where(
            SupplierBill.tenant_id == tenant_id,
            SupplierBill.status == "booked",
            SupplierBillLine.order_line.in_(order_lines),
        )
    ).all():
        if number in found:
            continue
        invoice_id = match.invoice_of_bill(db, tenant_id, bill_id)
        if ":" in (pieces or "") or (
            invoice_id is not None and _price_moved(db, tenant_id, invoice_id)
        ):
            found.append(number)
    return found


def difference_account(db: Session, tenant_id: UUID) -> UUID | None:
    found = _accounts(db, tenant_id)
    if found is None or not found.difference_account:
        return None
    return UUID(found.difference_account)


def price_books(assets: Any) -> _PriceBooks:
    """``assets`` is what buying hands to the register."""
    return _PriceBooks(assets)


__all__ = [
    "bills_holding",
    "book_return_rate",
    "difference_account",
    "price_books",
    "refusal",
    "unbook_return_rate",
]
