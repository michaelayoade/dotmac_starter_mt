"""An order line may say its goods become assets: one for each piece received.

The assets module is another's: whatever offers itself at
``procurement.assets`` makes them. Without it the question is not asked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import resolve

from dotmac_procurement import ports
from dotmac_procurement.contracts import (
    Refused,
)
from dotmac_procurement.settings import ASSET_LINES

POINT: Final = "procurement.assets"


class AssetMaker(Protocol):
    def make(
        self,
        ctx: ListContext,
        *,
        ref: str,
        name: str,
        category_id: UUID,
        cost: Decimal,
        currency: str,
        day: date,
        serial: str | None,
        supplier: str | None,
    ) -> None:
        """The same ``ref`` never makes two."""

    def made(self, ctx: ListContext, prefix: str) -> Mapping[str, Decimal | None]:
        """By reference, what each costs."""

    def serials(self, ctx: ListContext, prefix: str) -> Mapping[str, str | None]: ...

    def why_not(self, ctx: ListContext, ref: str) -> str | None: ...

    def withdraw(self, ctx: ListContext, ref: str, reason: str) -> None: ...


def maker() -> AssetMaker | None:
    found = active_contributions(POINT)
    return found[0].target if found else None  # type: ignore[attr-defined]


def prefix(order_line: UUID) -> str:
    """What the bill looks for when it corrects what these cost."""
    return f"order_line:{order_line}:"


def _serials(line: Any, pieces: int) -> list[str | None]:
    said = (line.serial_numbers or "").replace(",", "\n").splitlines()
    numbers: list[str | None] = [x.strip() for x in said if x.strip()]
    if not numbers:
        return [None] * pieces
    if len(numbers) != pieces or len(set(numbers)) != pieces:
        raise Refused("give one serial number for each piece that is an asset")
    return numbers


def line_value(ordered: Any, quantity: Decimal) -> Decimal:
    return (Decimal(ordered.unit_price) * quantity).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def numbers_of(said: str | None) -> list[int]:
    return [int(x) for x in (said or "").split(",") if x]


def free_numbers(taken: set[int], count: int) -> list[int]:
    out: list[int] = []
    number = 1
    while len(out) < count:
        if number not in taken:
            out.append(number)
        number += 1
    return out


def piece_costs(
    db: Any,
    tenant_id: Any,
    ordered: Any,
    numbers: Sequence[int],
    quantity: Decimal,
    rate: Decimal = Decimal(1),
) -> list[Decimal]:
    """In company money, what each piece of one delivery costs: the billed price
    where a bill came first, else the order's, the last taking the rounding."""
    cent = Decimal("0.01")
    pieces = int(quantity)
    one = (Decimal(ordered.unit_price) * rate).quantize(cent, rounding=ROUND_HALF_UP)
    total = (line_value(ordered, quantity) * rate).quantize(cent, ROUND_HALF_UP)
    out = [one] * (pieces - 1) + [total - one * (pieces - 1)]
    for index, number in enumerate(numbers):
        billed = ports.billed_piece(db, tenant_id, ordered.id, number)
        if billed is not None:
            out[index] = billed
    return out


def receive(
    ctx: ListContext,
    *,
    line: Any,
    ordered: Any,
    quantity: Decimal,
    currency: str,
    day: date,
    supplier: str | None,
    rate: Decimal = Decimal(1),
) -> None:
    """The billed price where a bill already pays for the piece, else the
    order's, without tax; a later bill corrects it."""
    made_by = maker()
    if made_by is None:
        raise Refused("assets are not installed: this line cannot be accepted")
    if not resolve(ctx.db, ASSET_LINES, tenant_id=ctx.tenant_id):
        raise Refused("receiving assets is switched off")
    if quantity != quantity.to_integral_value():
        raise Refused("assets are received in whole pieces")
    start = prefix(ordered.id)
    numbers = numbers_of(getattr(line, "asset_pieces", None))
    if not numbers:
        taken = {int(ref.rsplit(":", 1)[1]) for ref in made_by.made(ctx, start)}
        numbers = free_numbers(taken, int(quantity))
    costs = piece_costs(ctx.db, ctx.tenant_id, ordered, numbers, quantity, rate)
    serials = _serials(line, int(quantity))
    for number, serial, cost in zip(numbers, serials, costs, strict=True):
        made_by.make(
            ctx,
            ref=f"{start}{number}",
            name=ordered.description[:200],
            category_id=ordered.asset_category_id,
            cost=cost,
            currency=currency,
            day=day,
            serial=serial,
            supplier=supplier,
        )


__all__ = [
    "POINT",
    "AssetMaker",
    "free_numbers",
    "line_value",
    "maker",
    "numbers_of",
    "piece_costs",
    "prefix",
    "receive",
]
