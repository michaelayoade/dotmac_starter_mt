"""The value of stock, as one pure function for each direction.

``V``, the value held, is the truth; the unit cost is ``V / Q`` rounded, shown
and never fed back (so value and pieces cannot drift apart, D-57's family).

* average: a part issue takes ``V x q / Q``; the last piece takes all of ``V``;
* a method with its own cost (fixed price, lot, piece) takes ``q x cost``; when
  nothing is left the rest of ``V`` goes with it;
* below zero (only where the warehouse allows it) pieces are carried at the last
  unit cost, and what a later receipt changes is a difference.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from dotmac_inventory.valuation import quantize

_ZERO = Decimal("0.000000")


@dataclass(frozen=True, slots=True)
class Held:
    quantity: Decimal
    value: Decimal
    unit_cost: Decimal


@dataclass(frozen=True, slots=True)
class Change:
    after: Held
    #: Signed change of the value held.
    value: Decimal
    #: What was paid or computed that the held value does not take.
    difference: Decimal = _ZERO


def two_places(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _held(quantity: Decimal, value: Decimal, last: Decimal) -> Held:
    unit = quantize(value / quantity) if quantity > 0 else last
    return Held(quantize(quantity), quantize(value), unit)


def take_in(
    held: Held,
    quantity: Decimal,
    unit_cost: Decimal,
    carried: Decimal | None = None,
) -> Change:
    """``quantity`` comes in, bought at ``unit_cost``; ``carried`` is the exact
    value pieces bring with them from another warehouse."""
    paid = quantize(quantity * unit_cost) if carried is None else carried
    after_quantity = held.quantity + quantity
    if held.quantity < 0:
        value = quantize(after_quantity * unit_cost)
    else:
        value = quantize(held.value + paid)
    if after_quantity == 0:
        value = _ZERO
    after = _held(after_quantity, value, unit_cost)
    change = quantize(value - held.value)
    return Change(after, change, quantize(paid - change))


def take_out(held: Held, quantity: Decimal, cost: Decimal | None = None) -> Change:
    """``quantity`` goes out; ``cost`` is the method's own, None for average."""
    after_quantity = held.quantity - quantity
    if after_quantity == 0:
        taken = held.value
    elif cost is not None:
        taken = quantize(quantity * cost)
        if after_quantity > 0 and taken > held.value:
            taken = held.value
    elif after_quantity > 0:
        taken = quantize(held.value * quantity / held.quantity)
    else:
        over = quantize((quantity - max(held.quantity, _ZERO)) * held.unit_cost)
        taken = quantize(max(held.value, _ZERO) + over)
    value = quantize(held.value - taken)
    return Change(_held(after_quantity, value, held.unit_cost), -taken)


__all__ = ["Change", "Held", "take_in", "take_out", "two_places"]
