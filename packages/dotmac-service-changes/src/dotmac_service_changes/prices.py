"""What a change of plan costs, in words. The same words for every application;
whoever keeps plans gives the numbers."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal


def _money(amount: Decimal, currency: str) -> str:
    return f"{currency} {amount.quantize(Decimal('0.01'), ROUND_HALF_UP):,}"


def price_words(
    old: Decimal,
    new: Decimal,
    currency: str,
    *,
    period: tuple[datetime, datetime] | None,
    now: datetime,
    at_once: bool,
    unused_comes_back: bool,
) -> str:
    """``old`` and ``new`` are what a whole period costs. Changed at once, the
    difference for the days left of the running period is charged, or credited
    where unused time comes back; money is never paid out."""
    later = (
        f"From the next period: {_money(new, currency)} "
        f"(now {_money(old, currency)})."
    )
    if not at_once or period is None:
        return f"Nothing now. {later}"
    start, end = period
    left = Decimal((end - now).days) / Decimal(max((end - start).days, 1))
    part = (new - old) * left
    if part > 0:
        return f"Charged now: {_money(part, currency)}. {later}"
    if part < 0 and unused_comes_back:
        return f"Credited to your account now: {_money(-part, currency)}. {later}"
    return f"Nothing now. {later}"


__all__ = ["price_words"]
