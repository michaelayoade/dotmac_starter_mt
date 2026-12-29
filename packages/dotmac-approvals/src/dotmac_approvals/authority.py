"""Authority limits, the rules: which limit applies and whether an item fits. Pure.

A limit is per period and currency. A person's own limit replaces their roles'
for the same period and currency; otherwise the highest of their roles' applies.
No limit for the person or any role they hold: no limit. Amounts are only
compared and added up, in one currency, never converted: somebody limited only in
other currencies is refused, and so is everybody a missing role's limit might
bind. This and
`conditions` are the only files that name `Money`, and this one alone adds it
(ADR-0081).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from dotmac_kernel.money import Money, registered_currency

from dotmac_approvals.conditions import FactKind, InvalidFacts, loaded_value
from dotmac_approvals.contracts import ApprovalError
from dotmac_approvals.process_contracts import People, Who, WhoKind

Amount = Money


class OverAuthorityLimit(ApprovalError):
    """The item is more than this person may approve."""


class LimitPeriod(StrEnum):
    ITEM = "item"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    QUARTER = "quarter"
    YEAR = "year"


@dataclass(frozen=True, slots=True)
class LimitView:
    """One limit: who, over what stretch, and how much."""

    holder: Who
    period: LimitPeriod
    amount: Amount


def load_amount(stored: object) -> Amount:
    value = loaded_value(FactKind.AMOUNT, stored)
    if not isinstance(value, Money):
        raise ApprovalError("a stored amount is damaged")
    return value


def check_amount(amount: object) -> None:
    """An amount that can be limited or be a limit: typed and not negative."""
    if not isinstance(amount, Money) or amount < Money.zero(amount.currency):
        raise ApprovalError("a limit is an amount of zero or more")


def code_of(amount: Amount) -> str:
    """The currency an amount is in, as the limit rows name it."""
    return amount.currency.code


def covers(before: object, item: object) -> bool:
    """Is all of `item` inside an amount approved before, in the same currency?"""
    return (
        isinstance(before, Money)
        and isinstance(item, Money)
        and before.currency == item.currency
        and item <= before
    )


def check_limited_fact(code: str | None, facts: Mapping[str, object]) -> None:
    """A submission to a limited process must carry a usable amount."""
    if code is None:
        return
    value = facts.get(code)
    if not isinstance(value, Money):
        raise InvalidFacts(f"fact {code!r} is limited and must be supplied")
    if value < Money.zero(value.currency):
        raise InvalidFacts(f"fact {code!r} cannot be negative")


def applicable(
    limits: Iterable[LimitView], person_id: UUID, people: People, code: str
) -> dict[LimitPeriod, Amount]:
    """The one limit per period that binds this person for this currency.

    Refuses, rather than answering "unlimited", when a role holding a limit no
    longer exists, or when the person is limited for a period only in other
    currencies.
    """
    own: dict[LimitPeriod, Amount] = {}
    by_role: dict[LimitPeriod, Amount] = {}
    limited: list[LimitPeriod] = []
    missing: dict[LimitPeriod, str] = {}
    for limit in limits:
        if limit.holder.kind is WhoKind.PERSON:
            if limit.holder.ref != str(person_id):
                continue
            held = own
        else:
            members = people.role_members(limit.holder.ref)
            if members is None:
                missing[limit.period] = limit.holder.ref
                continue
            if person_id not in members:
                continue
            held = by_role
        limited.append(limit.period)
        if limit.amount.currency.code != code:
            continue
        if limit.period not in held or limit.amount > held[limit.period]:
            held[limit.period] = limit.amount
    for period, role in sorted(missing.items()):
        if period not in own:
            raise OverAuthorityLimit(
                f"there is no role {role!r}, which holds a {period} limit; remove "
                "that limit or restore the role"
            )
    bound = {**by_role, **own}
    for period in sorted(p for p in limited if p not in bound):
        raise OverAuthorityLimit(f"there is no {period} limit in {code} for them")
    return bound


def shortfall(
    period: LimitPeriod,
    limit: Amount,
    item: Amount,
    spent: Iterable[Amount] = (),
) -> str | None:
    """Why `item`, on top of what was already approved in the same currency,
    exceeds the limit."""
    total = item
    for earlier in spent:
        if earlier.currency == item.currency:
            total = total + earlier
    if total <= limit:
        return None
    over = "" if period is LimitPeriod.ITEM else f", making {total.amount}"
    return (
        f"{item.amount} {item.currency.code}{over} is over the {period} limit "
        f"of {limit.amount}"
    )


def typed_amount(text: str, code: str) -> Amount:
    """A limit as a person typed it, in a listed currency. More figures after
    the point than the currency has are refused, never rounded."""
    unit = registered_currency(code)
    if unit is None:
        raise ApprovalError("that is not a known three-letter code")
    typed = text.strip()
    if len(typed.partition(".")[2]) > unit.minor_units:
        raise ApprovalError("there are too many figures after the point")
    # The kernel's own errors here are not importable by this file's rule, and
    # anything that goes wrong means the same: this is not a usable amount.
    try:
        value = loaded_value(
            FactKind.AMOUNT,
            {"amount": typed, "currency": unit.code, "minor_units": unit.minor_units},
        )
    except Exception as error:
        raise ApprovalError("that is not an amount") from error
    check_amount(value)
    return value  # type: ignore[return-value]


def said_amount(amount: Amount) -> str:
    """An amount in words, for a screen."""
    return f"{amount.amount} {amount.currency.code}"
