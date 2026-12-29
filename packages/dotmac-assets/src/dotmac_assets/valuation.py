"""Impairment and revaluation: what of a change in value goes to the reserve and
what to the result. The arithmetic, without the database.

The amount an impairment may be taken back to (the "ceiling") is
written off month by month like the asset would have been."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class Change:
    """``value`` after; ``to_result`` above nought is income; ``to_reserve``
    above nought adds to the revaluation reserve."""

    value: Decimal
    to_result: Decimal
    to_reserve: Decimal
    reserve: Decimal
    prior_loss: Decimal
    impaired: Decimal
    reserve_used: Decimal


def _cent(value: Decimal, minor: int) -> Decimal:
    """In the currency's own decimals."""
    return value.quantize(Decimal(1).scaleb(-minor), ROUND_HALF_UP)


def impair(
    *,
    value: Decimal,
    ceiling: Decimal,
    recoverable: Decimal,
    reserve: Decimal,
    prior_loss: Decimal,
    impaired: Decimal,
    reserve_used: Decimal,
    minor: int = 2,
) -> Change:
    """A loss takes the reserve first; a recovery gives back no more than was
    taken and never passes what the value would be without impairment."""
    recoverable = _cent(recoverable, minor)
    result = to_reserve = ZERO
    after = value
    if recoverable < value:
        loss = value - recoverable
        to_reserve = -min(loss, reserve)
        result = -(loss + to_reserve)
        after = recoverable
        impaired -= result
        reserve_used -= to_reserve
    elif recoverable > value:
        back = max(
            ZERO,
            min(recoverable - value, ceiling - value, impaired + reserve_used),
        )
        result = min(back, impaired)
        to_reserve = min(back - result, reserve_used)
        after = value + result + to_reserve
        impaired -= result
        reserve_used -= to_reserve
    return Change(
        after,
        result,
        to_reserve,
        reserve + to_reserve,
        prior_loss,
        impaired,
        reserve_used,
    )


def revalue(
    *,
    value: Decimal,
    fair: Decimal,
    reserve: Decimal,
    prior_loss: Decimal,
    minor: int = 2,
) -> Change:
    """A rise first takes back an earlier loss to the result; a fall first uses
    up the reserve."""
    fair = _cent(fair, minor)
    difference = fair - value
    result = to_reserve = ZERO
    if difference > 0:
        result = min(difference, prior_loss)
        to_reserve = difference - result
        prior_loss -= result
    elif difference < 0:
        to_reserve = -min(-difference, reserve)
        result = difference - to_reserve
        prior_loss -= result
    return Change(
        fair, result, to_reserve, reserve + to_reserve, prior_loss, ZERO, ZERO
    )


__all__ = ["Change", "impair", "revalue"]
