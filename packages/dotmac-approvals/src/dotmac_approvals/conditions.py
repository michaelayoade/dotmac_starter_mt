"""Typed conditions over facts the owning module supplies. Pure.

No code and no expression text: a condition is a declared fact, one operator and
a value of the fact's own type. A fact a definition refers to but the
submission does not carry REFUSES the submission: treating it as "no match"
would let an item slip past the path meant for it.

Amounts (ADR-0081, amending ADR-0026 § 7a): the owning module supplies the
amount as the kernel's typed `Money`, and each limit names its own currency. A
different currency refuses the submission. Nothing here converts, holds a rate,
does arithmetic on amounts or touches a ledger; this file only compares, and it
is the only file in the module that may name `Money`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any

from dotmac_kernel.money import Currency, Money

from dotmac_approvals.contracts import ApprovalError

FactValue = str | int | bool | date | Money


class InvalidCondition(ApprovalError):
    """A condition names an unknown fact or a value of the wrong type."""


class InvalidFacts(ApprovalError):
    """A submission is missing a fact, or carries an unknown or mistyped one."""


class LimitCurrencyMismatch(InvalidFacts):
    """The submitted amount and a limit are in different currencies."""


class FactKind(StrEnum):
    TEXT = "text"
    WHOLE_NUMBER = "whole_number"
    YES_NO = "yes_no"
    DATE = "date"
    AMOUNT = "amount"


class Operator(StrEnum):
    EQUALS = "equals"
    NOT_EQUALS = "not_equals"
    ONE_OF = "one_of"
    GREATER_THAN = "greater_than"
    LESS_THAN = "less_than"


_ORDERED = frozenset({FactKind.WHOLE_NUMBER, FactKind.DATE, FactKind.AMOUNT})


@dataclass(frozen=True, slots=True)
class Fact:
    code: str
    kind: FactKind


@dataclass(frozen=True, slots=True)
class Condition:
    fact: str
    operator: Operator
    value: FactValue | tuple[FactValue, ...]


def is_of(kind: FactKind, value: object) -> bool:
    """Exact typing: `True` is not a whole number."""
    if kind is FactKind.TEXT:
        return type(value) is str
    if kind is FactKind.WHOLE_NUMBER:
        return type(value) is int
    if kind is FactKind.YES_NO:
        return type(value) is bool
    if kind is FactKind.AMOUNT:
        return type(value) is Money
    return type(value) is date


def _values(condition: Condition) -> tuple[FactValue, ...]:
    value = condition.value
    return value if isinstance(value, tuple) else (value,)


def check_condition(condition: Condition, facts: Mapping[str, Fact]) -> None:
    fact = facts.get(condition.fact)
    if fact is None:
        raise InvalidCondition(f"unknown fact {condition.fact!r}")
    if condition.operator is Operator.ONE_OF:
        if not isinstance(condition.value, tuple) or not condition.value:
            raise InvalidCondition(f"{condition.fact}: one_of needs a list of values")
        values: tuple[object, ...] = condition.value
    else:
        values = (condition.value,)
    if not all(is_of(fact.kind, value) for value in values):
        raise InvalidCondition(f"{condition.fact}: the value must be {fact.kind}")
    if (
        condition.operator in (Operator.GREATER_THAN, Operator.LESS_THAN)
        and fact.kind not in _ORDERED
    ):
        raise InvalidCondition(
            f"{condition.fact}: {fact.kind} values cannot be compared by size"
        )


def check_one_currency_per_fact(conditions: Iterable[Condition]) -> None:
    """Limits on one fact in two currencies would refuse every submission."""
    units: dict[str, Currency] = {}
    for condition in conditions:
        for limit in _values(condition):
            if isinstance(limit, Money):
                unit = units.setdefault(condition.fact, limit.currency)
                if unit != limit.currency:
                    raise InvalidCondition(
                        f"{condition.fact}: limits are in both {unit.code} "
                        f"({unit.minor_units} minor units) and {limit.currency.code} "
                        f"({limit.currency.minor_units} minor units)"
                    )


def check_facts(
    supplied: Mapping[str, FactValue],
    declared: Mapping[str, Fact],
    conditions: tuple[Condition, ...],
) -> None:
    """Every fact any condition refers to is present and typed, and every
    amount is in the currency of every limit it will be compared with."""
    missing = sorted({c.fact for c in conditions if c.fact not in supplied})
    if missing:
        raise InvalidFacts(f"missing facts: {', '.join(missing)}")
    for code, value in supplied.items():
        fact = declared.get(code)
        if fact is None:
            raise InvalidFacts(f"unknown fact {code!r}")
        if not is_of(fact.kind, value):
            raise InvalidFacts(f"fact {code!r} must be {fact.kind}")
    for condition in conditions:
        actual = supplied[condition.fact]
        if not isinstance(actual, Money):
            continue
        for limit in _values(condition):
            if isinstance(limit, Money) and limit.currency != actual.currency:
                raise LimitCurrencyMismatch(
                    f"{condition.fact} is in {actual.currency.code} but the limit "
                    f"is in {limit.currency.code}; no conversion is done here"
                )


def holds(condition: Condition, supplied: Mapping[str, FactValue]) -> bool:
    """Call after `check_condition` and `check_facts`."""
    actual = supplied[condition.fact]
    expected = condition.value
    if condition.operator is Operator.EQUALS:
        return actual == expected
    if condition.operator is Operator.NOT_EQUALS:
        return actual != expected
    if condition.operator is Operator.ONE_OF:
        return actual in _values(condition)
    if condition.operator is Operator.GREATER_THAN:
        return actual > expected  # type: ignore[operator]
    return actual < expected  # type: ignore[operator]


def stored_value(value: object) -> object:
    """A condition value as it is kept in the definition document."""
    if isinstance(value, tuple):
        return [stored_value(item) for item in value]
    if isinstance(value, Money):
        return {
            "amount": str(value.amount),
            "currency": value.currency.code,
            "minor_units": value.currency.minor_units,
        }
    return value.isoformat() if isinstance(value, date) else value


def loaded_value(
    kind: FactKind | None, value: Any
) -> FactValue | tuple[FactValue, ...]:
    """The inverse of `stored_value`, using the declared kind of the fact."""
    if isinstance(value, list):
        return tuple(loaded_value(kind, item) for item in value)  # type: ignore[misc]
    if kind is FactKind.DATE and isinstance(value, str):
        return date.fromisoformat(value)
    if kind is FactKind.AMOUNT and isinstance(value, dict):
        unit = Currency(value["currency"], value["minor_units"])
        return Money.of(value["amount"], unit)
    return value  # type: ignore[no-any-return]
