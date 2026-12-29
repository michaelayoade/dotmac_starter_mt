"""A bill and the assets its goods became.

Goods that were delivered became assets on the receipt, at the order's price:
the bill sets their cost to its own price, without tax (a bill's tax goes to
its tax account). A bill line without an order says itself that it buys assets.
The assets module is another's: whatever offers itself at ``payables.assets``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import active_contributions, missing_parts
from dotmac_kernel.display import company_currency
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import match
from dotmac_payables.contracts import (
    Refused,
)
from dotmac_payables.records import BillStatus, SupplierBill, SupplierBillLine

POINT: Final = "payables.assets"


class AssetMaker(Protocol):
    def make(
        self,
        ctx: ListContext,
        *,
        ref: str,
        name: str,
        category_id: UUID,
        cost: Decimal | None,
        currency: str,
        day: date,
        serial: str | None,
        supplier: str | None,
    ) -> None: ...

    def made(self, ctx: ListContext, prefix: str) -> Mapping[str, Decimal | None]:
        """By reference, what each already costs."""

    def why_not(self, ctx: ListContext, ref: str) -> str | None:
        """Why what this line made can't be withdrawn."""

    def gone(self, ctx: ListContext, ref: str) -> str:
        """Why this asset's cost can't change any more, or nothing."""

    def withdraw(self, ctx: ListContext, ref: str, reason: str) -> None:
        """Take out what was never used; nothing is booked here."""

    def correct(
        self,
        ctx: ListContext,
        *,
        order_line: UUID | None,
        ref: str,
        difference: Decimal,
        correction_ref: str,
        day: date,
    ) -> str:
        """The bill's price against the register's, booked from where the bill
        put it: ``cost``, or ``expense`` for one in use."""

    def rate_of(
        self, ctx: ListContext, order_line: UUID, number: int
    ) -> Decimal | None:
        """The rate of the delivery that brought this piece."""
        ...

    def is_asset_line(self, ctx: ListContext, order_line: UUID) -> bool:
        """Whether this order line says its goods become assets."""


def maker() -> AssetMaker | None:
    found = active_contributions(POINT)
    return found[0].target if found else None  # type: ignore[attr-defined]


def split(unit_price: Decimal, quantity: Decimal) -> list[Decimal]:
    """What each whole piece of a line costs; the last one takes the rest, so
    the pieces come to the line."""
    cent = Decimal("0.01")
    pieces = int(quantity)
    total = (Decimal(unit_price) * pieces).quantize(cent, rounding=ROUND_HALF_UP)
    one = Decimal(unit_price).quantize(cent, rounding=ROUND_HALF_UP)
    return [one] * (pieces - 1) + [total - one * (pieces - 1)]


def in_company(amount: Decimal, rate: Decimal) -> Decimal:
    return (amount * rate).quantize(Decimal("0.01"), ROUND_HALF_UP)


#: Where a correction went, as kept with the piece.
EXPENSED = "e"


def _pieces(said: str | None) -> list[tuple[int, Decimal, str]]:
    """``number``, ``number:difference`` (on its cost) or
    ``number:difference:e`` (expensed), as kept on the bill line."""
    out = []
    for one in (said or "").split(","):
        if one:
            number, difference, way = [*one.split(":"), "", ""][:3]
            out.append((int(number), Decimal(difference or 0), way))
    return out


def check_way(
    booked: str, went: str, gone: str = "", instead: str = "set the rule back"
) -> None:
    """An undoing goes back the way it was booked; where the register would
    now take it elsewhere, nothing is undone."""
    if went == "already" or (went == "expense") == (booked == EXPENSED):
        return
    was = "expense" if booked == EXPENSED else "the asset's cost"
    if gone and booked != EXPENSED:
        raise Refused(
            f"Nothing was changed. This price went to the asset's cost and the "
            f"asset {gone}: {instead}."
        )
    raise Refused(
        f"Nothing was changed. This price went to {was} and would now be undone "
        'the other way: set the category\'s "another price once in use" back '
        "first."
    )


def _numbers(said: str | None) -> list[int]:
    return [number for number, _, _ in _pieces(said)]


def _held(db: Session, tenant_id: UUID, order_line: UUID) -> list[Any]:
    """The booked bills' lines that say which pieces they pay for."""
    return list(
        db.scalars(
            select(SupplierBillLine)
            .join(SupplierBill, SupplierBill.id == SupplierBillLine.bill)
            .where(
                SupplierBillLine.tenant_id == tenant_id,
                SupplierBillLine.order_line == order_line,
                SupplierBillLine.asset_pieces.is_not(None),
                SupplierBill.status == BillStatus.BOOKED,
            )
        )
    )


def piece_cost(
    db: Session, tenant_id: UUID, order_line: UUID, number: int
) -> Decimal | None:
    """The billed price of one piece, where a booked bill pays for it."""
    for line in _held(db, tenant_id, order_line):
        numbers = _numbers(line.asset_pieces)
        if number in numbers:
            shares = split(line.unit_price, line.billed)
            bill = db.get(SupplierBill, line.bill)
            assert bill is not None
            rate = bill.rate or Decimal(1)
            at = numbers.index(number)
            if at < len(shares) - 1:
                return in_company(shares[at], rate)
            # the last piece takes the cent, so the pieces make the bill's total
            others = sum((in_company(x, rate) for x in shares[:-1]), Decimal(0))
            return in_company(sum(shares, Decimal(0)), rate) - others
    return None


def _claim(ctx: ListContext, bill: Any, line: Any) -> list[int]:
    """The lowest pieces no other booked bill pays for, kept on the line: a
    reversed bill's are free again."""
    order_line = UUID(str(line.order_line))
    taken = {
        number
        for other in _held(ctx.db, ctx.tenant_id, order_line)
        if other.bill != bill.id
        for number in _numbers(other.asset_pieces)
    }
    mine: list[int] = []
    number = 1
    while len(mine) < int(line.billed):
        if number not in taken:
            mine.append(number)
        number += 1
    line.asset_pieces = ",".join(str(x) for x in mine)
    return mine


def on_booking(
    ctx: ListContext, bill: Any, lines: Sequence[Any], invoice_id: UUID
) -> Decimal:
    """Make or correct the assets, in company money. Returns what the bill's
    rate differs from the delivery's on delivered pieces: exchange difference,
    never part of a cost."""
    made_by = maker()
    if made_by is None and (missing := missing_parts(POINT)):
        # who makes the assets is off: a bill for any waits
        ordered = [UUID(str(line.order_line)) for line in lines if line.order_line]
        if match.may_make_assets(ctx.db, ctx.tenant_id, ordered):
            raise Refused(
                f"{' and '.join(missing)} is switched off: a bill for goods that "
                "become assets can't be booked"
            )
    expensed = 0
    company = company_currency(ctx.db, ctx.tenant_id)
    billed_rate = bill.rate or Decimal(1)
    rate_part = Decimal(0)
    for line in lines:
        direct = line.asset_category_id is not None
        if direct and line.order_line:
            raise Refused("say on the order line that it is an asset")
        if direct:
            if made_by is None:
                raise Refused("assets are not installed")
            if not resolve(ctx.db, match.ASSET_LINES, tenant_id=ctx.tenant_id):
                raise Refused("buying assets on a bill is switched off")
        elif not (
            line.order_line
            and made_by is not None
            and made_by.is_asset_line(ctx, UUID(str(line.order_line)))
        ):
            continue
        if line.billed != line.billed.to_integral_value():
            raise Refused("assets are bought in whole pieces")
        costs = split(line.unit_price, line.billed)
        if direct:
            total = in_company(sum(costs, Decimal(0)), billed_rate)
            costs = [in_company(x, billed_rate) for x in costs]
            costs[-1] = total - sum(costs[:-1], Decimal(0))
            for number, cost in enumerate(costs, 1):
                made_by.make(
                    ctx,
                    ref=f"bill_line:{line.id}:{number}",
                    name=line.description[:200],
                    category_id=line.asset_category_id,
                    cost=cost,
                    currency=company,
                    day=bill.billed_on,
                    serial=None,
                    supplier=str(bill.supplier),
                )
            continue
        order_line = UUID(str(line.order_line))
        start = f"order_line:{line.order_line}:"
        made = made_by.made(ctx, start)
        said = []
        # pieces not yet delivered take this price on the receipt
        for number, cost in zip(_claim(ctx, bill, line), costs, strict=True):
            held = made.get(f"{start}{number}")
            difference = Decimal(0)
            if held is not None:
                # at the delivery's rate; the rest is the rate's
                delivered = made_by.rate_of(ctx, order_line, number) or billed_rate
                priced = in_company(cost, delivered)
                difference = priced - held
                rate_part += in_company(cost, billed_rate) - priced
            kept = str(number)
            if difference:
                went = made_by.correct(
                    ctx,
                    order_line=order_line,
                    ref=f"{start}{number}",
                    difference=difference,
                    correction_ref=f"bill_line:{line.id}:{number}",
                    day=bill.billed_on,
                )
                kept += f":{difference}"
                if went == "expense":
                    kept += f":{EXPENSED}"
                    expensed += 1
            said.append(kept)
        line.asset_pieces = ",".join(said)
    if expensed:
        bill.asset_note = f"{expensed} in use: difference expensed"
    return rate_part


def on_reversal(
    ctx: ListContext, lines: Sequence[Any], *, reason: str, day: date
) -> None:
    """What the bill's own lines made is withdrawn, or the reversal refused;
    what it corrected on an order's assets is corrected back."""
    made_by = maker()
    if made_by is None:
        if any(line.asset_category_id or line.asset_pieces for line in lines):
            off = " and ".join(missing_parts(POINT)) or "assets"
            raise Refused(
                f"{off} is switched off: what this bill made or priced can't be undone"
            )
        return
    for line in lines:
        if line.asset_category_id is not None:
            refs = list(made_by.made(ctx, f"bill_line:{line.id}:"))
            for ref in refs:
                if why := made_by.why_not(ctx, ref):
                    raise Refused(why)
            for ref in refs:
                made_by.withdraw(ctx, ref, reason)
        elif line.order_line and line.asset_pieces:
            start = f"order_line:{line.order_line}:"
            made = made_by.made(ctx, start)
            for number, difference, way in _pieces(line.asset_pieces):
                if difference and f"{start}{number}" in made:
                    went = made_by.correct(
                        ctx,
                        order_line=UUID(str(line.order_line)),
                        ref=f"{start}{number}",
                        difference=-difference,
                        correction_ref=f"bill_line:{line.id}:{number}:undo",
                        day=day,
                    )
                    check_way(
                        way,
                        went,
                        made_by.gone(ctx, f"{start}{number}"),
                        "enter the supplier's credit note instead",
                    )


__all__ = [
    "POINT",
    "AssetMaker",
    "check_way",
    "maker",
    "on_booking",
    "on_reversal",
    "piece_cost",
    "split",
]
