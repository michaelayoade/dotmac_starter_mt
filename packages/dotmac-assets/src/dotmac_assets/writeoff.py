"""What a month's write-off takes, exact and without the database.

Equal parts of what is left, or a falling share of the value; never below the
rest value, and the last month takes what remains."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

from dotmac_kernel.money import DEFAULT_ROUNDING, currency

#: Six decimals: what an amount column holds.
_STEP = Decimal("0.000001")


def money_step(code: str) -> Decimal:
    """The smallest amount of a currency."""
    return Decimal(1).scaleb(-currency(code).minor_units)


class Method(StrEnum):
    STRAIGHT_LINE = "straight_line"
    DECLINING_BALANCE = "declining_balance"
    DOUBLE_DECLINING = "double_declining"


class Period(StrEnum):
    """How often a kind of book is written off."""

    MONTH = "month"
    YEAR = "year"


class YearlyOf(StrEnum):
    """What the yearly share is a share of."""

    COST = "cost"
    COST_LESS_FIRST = "cost_less_first"
    LEFT = "left"


@dataclass(frozen=True, slots=True)
class YearRule:
    """A kind of book written off by the year. Every figure is the company's
    own: no law stands in code."""

    first_percent: Decimal = Decimal(0)
    yearly_percent: Decimal = Decimal(0)
    yearly_of: YearlyOf = YearlyOf.COST
    yearly_in_first_year: bool = True
    first_year_by_months: bool = False
    disposal_year_counts: bool = False
    #: The month the year starts in, 1 to 12.
    year_start_month: int = 1

    def held(self) -> dict[str, object]:
        """As a book keeps it: a later change of the terms moves nothing."""
        return {
            "first_percent": str(self.first_percent),
            "yearly_percent": str(self.yearly_percent),
            "yearly_of": self.yearly_of.value,
            "yearly_in_first_year": self.yearly_in_first_year,
            "first_year_by_months": self.first_year_by_months,
            "disposal_year_counts": self.disposal_year_counts,
            "year_start_month": self.year_start_month,
        }

    @staticmethod
    def of(held: Mapping[str, object]) -> YearRule:
        return YearRule(
            first_percent=Decimal(str(held["first_percent"])),
            yearly_percent=Decimal(str(held["yearly_percent"])),
            yearly_of=YearlyOf(str(held["yearly_of"])),
            yearly_in_first_year=bool(held["yearly_in_first_year"]),
            first_year_by_months=bool(held["first_year_by_months"]),
            disposal_year_counts=bool(held["disposal_year_counts"]),
            year_start_month=int(str(held["year_start_month"])),
        )


def year_end(month: date, year_start_month: int) -> date:
    """The first day of the last month of the year ``month`` falls in."""
    last = 12 if year_start_month == 1 else year_start_month - 1
    return date(month.year + (1 if month.month > last else 0), last, 1)


def year_charge(
    rule: YearRule,
    *,
    cost: Decimal,
    value: Decimal,
    stays: Decimal,
    first_year: bool,
    months_in_year: int = 12,
    minor: int = 2,
) -> Decimal:
    """What one year takes, rounded once. Never below what stays; the year that
    reaches it takes what is left. The first-year share counts in full whenever
    the asset started; "by months" applies to the yearly share."""
    left = max(Decimal(0), value - stays)
    first = cost * rule.first_percent / 100 if first_year else Decimal(0)
    part = Decimal(0)
    if not first_year or rule.yearly_in_first_year:
        if rule.yearly_of is YearlyOf.COST:
            base = cost
        elif rule.yearly_of is YearlyOf.COST_LESS_FIRST:
            base = cost - cost * rule.first_percent / 100
        else:
            base = value - first
        part = max(Decimal(0), base) * rule.yearly_percent / 100
        if first_year and rule.first_year_by_months:
            part = part * months_in_year / 12
    amount = (first + part).quantize(Decimal(1).scaleb(-minor), ROUND_HALF_UP)
    return left.quantize(_STEP, rounding=DEFAULT_ROUNDING) if amount >= left else amount


def year_parts(
    rule: YearRule,
    *,
    cost: Decimal,
    written_off: Decimal,
    stays: Decimal,
    taken: int,
    start_on: date,
    written_through: date,
    through: date,
    minor: int = 2,
) -> list[tuple[date, Decimal]]:
    """``(year's last month, amount)`` for each year not yet accounted for
    whose last month is not after ``through``'s. Each year is worked and rounded
    by itself; a year that takes nothing is still one."""
    amount, parts = Decimal(0), []
    end = year_end(month_after(written_through), rule.year_start_month)
    while end <= first_of_month(through):
        first_year = taken + len(parts) == 0
        months = 12
        if first_year:
            months = max(1, min(12, months_between(month_before(start_on), end)))
        part = year_charge(
            rule,
            cost=cost,
            value=cost - written_off - amount,
            stays=stays,
            first_year=first_year,
            months_in_year=months,
            minor=minor,
        )
        amount += part
        parts.append((end, part))
        end = end.replace(year=end.year + 1)
    return parts


def take_years(
    rule: YearRule,
    *,
    cost: Decimal,
    written_off: Decimal,
    stays: Decimal,
    taken: int,
    start_on: date,
    written_through: date,
    through: date,
    minor: int = 2,
) -> tuple[Decimal, int]:
    """``(amount, years)``: :func:`year_parts` added up."""
    parts = year_parts(
        rule,
        cost=cost,
        written_off=written_off,
        stays=stays,
        taken=taken,
        start_on=start_on,
        written_through=written_through,
        through=through,
        minor=minor,
    )
    return sum((part for _, part in parts), Decimal(0)), len(parts)


def first_of_month(day: date) -> date:
    return day.replace(day=1)


def months_between(after: date, through: date) -> int:
    """How many months follow ``after``'s month up to ``through``'s month."""
    return (through.year - after.year) * 12 + through.month - after.month


def month_before(day: date) -> date:
    first = first_of_month(day)
    if first.month == 1:
        return first.replace(year=first.year - 1, month=12)
    return first.replace(month=first.month - 1)


def month_after(day: date) -> date:
    first = first_of_month(day)
    if first.month == 12:
        return first.replace(year=first.year + 1, month=1)
    return first.replace(month=first.month + 1)


def months_on(day: date, count: int) -> date:
    """The first day of the month ``count`` months after ``day``'s."""
    year, month = divmod(day.year * 12 + day.month - 1 + count, 12)
    return date(year, month + 1, 1)


def whole_years(year_start_month: int, after: date, day: date) -> int:
    """How many years lie wholly after ``after``'s month and before ``day``'s."""
    end = year_end(month_after(after), year_start_month)
    if months_between(after, end) < 12:
        end = end.replace(year=end.year + 1)
    count = 0
    while end < first_of_month(day):
        count, end = count + 1, end.replace(year=end.year + 1)
    return count


def charge(
    *,
    value: Decimal,
    residual: Decimal,
    months: int,
    taken: int,
    periods: int,
    method: Method,
    minor: int = 2,
) -> tuple[Decimal, int]:
    """``(amount, months used)`` for ``periods`` months of an asset now worth
    ``value``, of ``months`` in all with ``taken`` done."""
    step = Decimal(1).scaleb(-minor)
    remaining = months - taken
    periods = min(periods, remaining)
    left = max(Decimal(0), value - residual)
    if periods <= 0 or left == 0:
        return Decimal(0), 0
    if method is Method.STRAIGHT_LINE:
        if periods == remaining:
            return left.quantize(_STEP, rounding=DEFAULT_ROUNDING), periods
        amount = (left * periods / remaining).quantize(step, ROUND_HALF_UP)
        return min(amount, left), periods
    factor = 2 if method is Method.DOUBLE_DECLINING else 1
    current, used = value, 0
    for offset in range(periods):
        open_amount = max(Decimal(0), current - residual)
        if open_amount == 0:
            break
        if offset + 1 == remaining:
            amount = open_amount
        else:
            amount = min(
                open_amount,
                (current * factor / months).quantize(step, ROUND_HALF_UP),
            )
        current -= amount
        used += 1
    return (value - current).quantize(_STEP, rounding=DEFAULT_ROUNDING), used


__all__ = [
    "Method",
    "Period",
    "YearRule",
    "YearlyOf",
    "charge",
    "first_of_month",
    "month_after",
    "month_before",
    "months_between",
    "take_years",
    "year_charge",
    "year_end",
]
